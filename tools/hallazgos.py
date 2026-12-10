#!/usr/bin/env python3
"""Une, exporta y mide hallazgos de seguridad.

Entradas aceptadas (se detectan solas):

- ``findings.json`` del motor de Cloudflare
  (``core/vendor/cloudflare-security-audit/report-schema.json``).
- Tablas Markdown de los reportes de sec-agent-matrix
  (``SAST_RAW_FINDINGS.md``, ``AUDIT_REPORT.md``…), con columnas ``ID`` y
  ``Archivo:línea`` / ``File:line`` / ``Componente / línea``.
- JSON simple: lista de objetos con ``id``, ``archivo``/``file``,
  ``linea``/``line``, ``cwe``, ``clase``/``class``, ``titulo``/``title``…
- La salida de ``unir`` (se puede volver a unir).

Subcomandos:

    unir    une y deduplica por archivo + línea + clase (y por fingerprint del
            motor), conserva la mejor evidencia y cuenta en cuántas pasadas
            apareció cada hallazgo.
    sarif   exporta a SARIF 2.1.0 para GitHub code scanning (sin rechazados).
    recall  compara contra una lista esperada y da recall y precisión.

Uso:
    python3 tools/hallazgos.py unir run-1/findings.json run-2/findings.json \\
        reports/SAST_RAW_FINDINGS.md -o reports/HALLAZGOS_UNIDOS.json
    python3 tools/hallazgos.py sarif reports/HALLAZGOS_UNIDOS.json -o reports/hallazgos.sarif
    python3 tools/hallazgos.py recall run-1/findings.json --esperados tests/bench/demo-target.json

``-o`` solo escribe bajo ``./reports/`` (la autoridad de las Fases 1 y 2); para
otro destino usa la salida estándar (``> archivo``).

Sin dependencias: solo la biblioteca estándar. No abre los archivos citados por
los hallazgos ni hace peticiones de red: solo lee las entradas indicadas.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 20 * 1024 * 1024
FORMATO_UNIDO = "sec-agent-matrix/hallazgos-unidos"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"

# Clases normalizadas: id → (nombre de regla SARIF, descripción, CWE principal).
CLASES: dict[str, tuple[str, str, str | None]] = {
    "sqli": ("SqlInjection", "SQL or NoSQL injection", "CWE-89"),
    "xss": ("CrossSiteScripting", "Cross-site scripting", "CWE-79"),
    "command-injection": ("CommandInjection", "OS command injection", "CWE-78"),
    "code-injection": ("CodeInjection", "Code injection", "CWE-94"),
    "ssti": ("TemplateInjection", "Server-side template injection", "CWE-1336"),
    "path-traversal": ("PathTraversal", "Path traversal", "CWE-22"),
    "ssrf": ("ServerSideRequestForgery", "Server-side request forgery", "CWE-918"),
    "csrf": ("CrossSiteRequestForgery", "Cross-site request forgery", "CWE-352"),
    "open-redirect": ("OpenRedirect", "Open redirect", "CWE-601"),
    "xxe": ("XmlExternalEntity", "XML external entity", "CWE-611"),
    "deserialization": ("InsecureDeserialization", "Insecure deserialization", "CWE-502"),
    "access-control": ("BrokenAccessControl", "Broken access control (IDOR/BOLA, missing authorization)", "CWE-639"),
    "authentication": ("BrokenAuthentication", "Broken authentication", "CWE-287"),
    "hardcoded-secret": ("HardcodedSecret", "Hard-coded credentials or secrets", "CWE-798"),
    "verbose-error": ("VerboseError", "Verbose errors or stack traces exposed", "CWE-209"),
    "info-disclosure": ("InformationDisclosure", "Information disclosure", "CWE-200"),
    "security-headers": ("SecurityHeaders", "Missing or weak security headers", "CWE-693"),
    "insecure-config": ("InsecureConfiguration", "Insecure configuration (CORS, cookies, fail-open)", "CWE-16"),
    "weak-crypto": ("WeakCryptography", "Weak cryptography, hashing or randomness", "CWE-327"),
    "resource-exhaustion": ("ResourceExhaustion", "Uncontrolled resource consumption", "CWE-400"),
    "supply-chain": ("SupplyChain", "Vulnerable or untrusted dependency", "CWE-1395"),
    "other": ("Other", "Other security finding", None),
}

_CWE_CLASE: dict[int, str] = {}
for _clase, _cwes in {
    "sqli": (89, 564, 943),
    "xss": (79, 80, 83, 87),
    "command-injection": (77, 78, 88),
    "code-injection": (94, 95, 96),
    "ssti": (1336,),
    "path-traversal": (22, 23, 35, 36, 73),
    "ssrf": (918,),
    "csrf": (352,),
    "open-redirect": (601,),
    "xxe": (611, 776),
    "deserialization": (502,),
    "access-control": (284, 285, 269, 566, 639, 732, 862, 863, 915),
    "authentication": (287, 288, 290, 294, 306, 307, 384, 521, 613, 620, 640, 347),
    "hardcoded-secret": (259, 321, 798),
    "verbose-error": (209, 210, 211, 215, 489, 1295),
    "info-disclosure": (200, 201, 212, 359, 497, 526, 532, 538, 540, 548),
    "security-headers": (693, 1021, 1022),
    "insecure-config": (16, 346, 614, 636, 942, 1004, 1275),
    "weak-crypto": (256, 261, 312, 319, 326, 327, 328, 330, 331, 338, 759, 760, 916),
    "resource-exhaustion": (400, 405, 770, 799, 834, 1333),
    "supply-chain": (494, 829, 937, 1035, 1104, 1395),
}.items():
    for _cwe in _cwes:
        _CWE_CLASE[_cwe] = _clase

# Orden importante: la primera coincidencia gana.
_PALABRAS: list[tuple[str, re.Pattern]] = [
    (c, re.compile(p, re.IGNORECASE))
    for c, p in (
        ("sqli", r"\bsql\s*i(njection)?\b|\bsqli\b|inyecci[oó]n\s+(de\s+)?sql|nosql\s+injection|sql\s+(concatenat|string\s+format)|concatenaci[oó]n[^|]{0,40}(sql|consulta)|consulta\s+sql"),
        ("xss", r"\bxss\b|cross[- ]site\s+scripting|html\s+injection|script\s+injection|inyecci[oó]n\s+de\s+(html|script)"),
        ("ssti", r"template\s+injection|\bssti\b|inyecci[oó]n\s+de\s+plantillas"),
        ("command-injection", r"command\s+injection|os\s+command|shell\s+injection|inyecci[oó]n\s+de\s+comandos"),
        ("code-injection", r"code\s+injection|inyecci[oó]n\s+de\s+c[oó]digo|\beval\s*\("),
        ("path-traversal", r"path\s+traversal|directory\s+traversal|recorrido\s+de\s+(rutas|directorios)|\.\./"),
        ("ssrf", r"\bssrf\b|server[- ]side\s+request\s+forgery"),
        ("csrf", r"\bcsrf\b|\bxsrf\b|cross[- ]site\s+request\s+forgery"),
        ("open-redirect", r"open\s+redirect|redirecci[oó]n\s+abierta"),
        ("xxe", r"\bxxe\b|xml\s+external\s+entit"),
        ("deserialization", r"deserializ|deseriali"),
        ("access-control", r"\bidor\b|\bbola\b|insecure\s+direct\s+object|ownership|propietari|access\s+control|control\s+de\s+acceso|authori[sz]ation|autorizaci[oó]n|cross[- ]tenant|entre\s+inquilinos|privilege\s+escalation|escalada\s+de\s+privilegios"),
        ("authentication", r"authentication\s+bypass|missing\s+authentication|bypass\s+de\s+autenticaci[oó]n|omisi[oó]n\s+de\s+autenticaci[oó]n|brute[- ]?force|fuerza\s+bruta|credential\s+stuffing|session\s+fixation|fijaci[oó]n\s+de\s+sesi[oó]n|\bjwt\b"),
        ("hardcoded-secret", r"hard[- ]?coded\s+(credential|secret|password|key|token)|(secreto|credencial|clave|token)e?s?\s+(embebid|en\s+el\s+c[oó]digo|hardcode)|secret\s+in\s+source"),
        ("verbose-error", r"traceback|stack\s*trace|verbose\s+error|errores?\s+verbos|debug\s+mode|modo\s+debug"),
        ("weak-crypto", r"weak\s+(hash|cipher|crypto|random)|\bmd5\b|\bsha-?1\b|\becb\b|insecure\s+random|criptograf[ií]a\s+d[eé]bil|plaintext\s+password|contrase[nñ]as?\s+en\s+(texto\s+)?plano|math\.random"),
        ("info-disclosure", r"information\s+disclosure|info(rmation)?\s+leak|environment\s+variables|variables\s+de\s+entorno|os\.environ|exposes?\s+(the\s+)?(env|config|secret|internal)|fuga\s+de\s+(configuraci[oó]n|informaci[oó]n|datos)|exposici[oó]n\s+de\s+(informaci[oó]n|configuraci[oó]n|datos)|data\s+exposure"),
        ("security-headers", r"security\s+headers?|cabeceras?\s+de\s+seguridad|\bcsp\b|content[- ]security[- ]policy|\bhsts\b|x-frame-options|clickjacking|x-content-type-options|server\s+header|cabecera\s+server"),
        ("insecure-config", r"\bcors\b|httponly|samesite|secure\s+flag|fail[- ]open|falla\s+abierto|insecure\s+default"),
        ("resource-exhaustion", r"denial\s+of\s+service|\bdos\b|resource\s+exhaustion|agotamiento|sin\s+l[ií]mite|unbounded|rate[- ]limit|redos"),
        ("supply-chain", r"vulnerable\s+dependenc|dependencia\s+vulnerable|known\s+cve|\bcve-\d{4}-\d+|supply[- ]chain|cadena\s+de\s+suministro|typosquat"),
    )
]

SEVERIDADES = ("informational", "low", "medium", "high", "critical")
_RANGO_SEV = {s: i for i, s in enumerate(SEVERIDADES)}
_SEV_NUM = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0", "informational": "0.0"}
_RANGO_VEREDICTO = {"confirmed": 3, "needs_validation": 2, "unverified": 1, "rejected": 0}
_BASE_PUNTAJE = {"confirmed": 30, "needs_validation": 20, "unverified": 10, "rejected": 0}


class ErrorHallazgos(Exception):
    """Entrada inválida o ilegible."""


# --------------------------------------------------------------------------
# Normalización
# --------------------------------------------------------------------------


def normalizar_ruta(valor) -> str | None:
    """Ruta relativa al repositorio auditado, o None si no es segura."""
    if not isinstance(valor, str):
        return None
    ruta = valor.strip().strip("`").strip().replace("\\", "/")
    if ruta.startswith("/src/"):  # montaje de solo lectura del sandbox
        ruta = ruta[len("/src/") :]
    while ruta.startswith("./"):
        ruta = ruta[2:]
    ruta = re.sub(r"/{2,}", "/", ruta)
    if not ruta or ruta.startswith("/") or re.match(r"^[A-Za-z]:/", ruta):
        return None
    partes = PurePosixPath(ruta).parts
    if any(p in ("..", ".") for p in partes):
        return None
    return "/".join(partes)


def _entero(valor) -> int | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor if valor >= 1 else None
    if isinstance(valor, str) and re.fullmatch(r"\s*\d+\s*", valor):
        numero = int(valor)
        return numero if numero >= 1 else None
    return None


def _cwe(texto: str | None) -> str | None:
    if not texto:
        return None
    match = re.search(r"CWE[-\s]?(\d+)", str(texto), re.IGNORECASE)
    return f"CWE-{int(match.group(1))}" if match else None


def clasificar(texto: str, cwe: str | None = None, explicita: str | None = None) -> str:
    """Clase normalizada: explícita > CWE > palabras clave > ``other``."""
    if explicita:
        valor = str(explicita).strip().lower()
        if valor in CLASES:
            return valor
    numero = _cwe(cwe) or _cwe(texto)
    if numero:
        clase = _CWE_CLASE.get(int(numero.split("-")[1]))
        if clase:
            return clase
    for clase, patron in _PALABRAS:
        if patron.search(texto or ""):
            return clase
    return "other"


def _severidad(valor) -> str | None:
    if valor is None:
        return None
    texto = str(valor).strip().strip("*").strip().lower()
    if not texto:
        return None
    for patron, sev in (
        (r"cr[ií]tic", "critical"),
        (r"\balt[ao]\b|\bhigh\b", "high"),
        (r"\bmedi[ao]\b|\bmedium\b|\bmoderad", "medium"),
        (r"\bbaj[ao]\b|\blow\b", "low"),
        (r"\binfo", "informational"),
    ):
        if re.search(patron, texto):
            return sev
    match = re.match(r"(\d+(?:\.\d+)?)", texto)
    if match:
        puntaje = float(match.group(1))
        if puntaje <= 10:
            if puntaje >= 9:
                return "critical"
            if puntaje >= 7:
                return "high"
            if puntaje >= 4:
                return "medium"
            if puntaje > 0:
                return "low"
            return "informational"
    return None


def _veredicto(valor, por_contexto: bool = False) -> str:
    texto = str(valor or "").lower()
    if re.search(r"falso\s+positivo|false\s+positive|descartad|discarded|rejected|rechazad", texto):
        return "rejected"
    if re.search(r"needs.validation|requiere\s+validaci|por\s+validar|pendiente\s+de\s+validaci", texto):
        return "needs_validation"
    if re.search(r"confirm", texto):
        return "confirmed"
    return "rejected" if por_contexto else "unverified"


def _base(fuente: str, origen: str) -> dict:
    return {
        "id": "",
        "titulo": "",
        "descripcion": "",
        "clase": "other",
        "cwe": None,
        "archivo": None,
        "linea": None,
        "veredicto": "unverified",
        "severidad": None,
        "origen": origen,
        "fuente": fuente,
        "pasadas": [fuente],
        "huellas": [],
        "puntaje_evidencia": 0,
        "registro": None,
    }


def normalizar_cloudflare(registro: dict, fuente: str) -> dict:
    """Registro de findings.json (confirmed / needs_validation / rejected)."""
    r = _base(fuente, "cloudflare")
    veredicto = registro.get("verdict")
    r["veredicto"] = veredicto if veredicto in _RANGO_VEREDICTO else "unverified"
    r["id"] = str(registro.get("fingerprint") or "")
    r["huellas"] = [r["id"]] if r["id"] else []
    r["titulo"] = str(registro.get("title") or "")
    r["descripcion"] = str(registro.get("description") or "")
    causa = registro.get("root_cause") or registro.get("claimed_root_cause") or ""
    texto = " ".join([r["titulo"], r["descripcion"], str(causa), r["id"]])
    r["cwe"] = _cwe(texto)
    r["clase"] = clasificar(texto, r["cwe"], registro.get("class") or registro.get("clase"))

    traza = registro.get("trace") if isinstance(registro.get("trace"), list) else []
    evidencia = registro.get("evidence") if isinstance(registro.get("evidence"), list) else []
    ubicacion = None
    sumideros = [t for t in traza if isinstance(t, dict) and t.get("kind") == "sink"]
    for candidato in (sumideros[-1:] or traza[-1:]) + evidencia[:1]:
        if isinstance(candidato, dict) and normalizar_ruta(candidato.get("file")):
            ubicacion = candidato
            break
    if ubicacion:
        r["archivo"] = normalizar_ruta(ubicacion.get("file"))
        r["linea"] = _entero(ubicacion.get("line"))

    severidad = registro.get("severity")
    if r["veredicto"] == "confirmed" and isinstance(severidad, dict):
        r["severidad"] = _severidad(severidad.get("overall_severity"))

    puntaje = _BASE_PUNTAJE.get(r["veredicto"], 0) + 2 * len(traza) + len(evidencia)
    ejecucion = registro.get("execution")
    if isinstance(ejecucion, dict) and ejecucion.get("observed_result"):
        puntaje += 5
    if registro.get("remediation"):
        puntaje += 3
    r["puntaje_evidencia"] = puntaje
    r["registro"] = registro
    return r


def normalizar_simple(registro: dict, fuente: str) -> dict:
    """Objeto JSON simple (p. ej. hallazgos de sec-agent-matrix exportados)."""
    def campo(*nombres):
        for nombre in nombres:
            if registro.get(nombre) not in (None, ""):
                return registro[nombre]
        return None

    r = _base(fuente, str(campo("origen", "source") or "sec-agent-matrix"))
    r["id"] = str(campo("id", "ID") or "")
    r["titulo"] = str(campo("titulo", "title", "descripcion", "description") or "")
    r["descripcion"] = str(campo("descripcion", "description") or "")
    r["archivo"] = normalizar_ruta(campo("archivo", "file", "path", "ruta"))
    r["linea"] = _entero(campo("linea", "line"))
    r["cwe"] = _cwe(campo("cwe", "CWE")) or _cwe(r["titulo"] + " " + r["descripcion"])
    r["clase"] = clasificar(r["titulo"] + " " + r["descripcion"], r["cwe"], campo("clase", "class"))
    r["veredicto"] = (
        campo("veredicto", "verdict")
        if campo("veredicto", "verdict") in _RANGO_VEREDICTO
        else _veredicto(campo("estado", "status", "veredicto", "verdict"))
    )
    r["severidad"] = _severidad(campo("severidad", "severity"))
    r["puntaje_evidencia"] = (
        _BASE_PUNTAJE.get(r["veredicto"], 0) + (1 if r["cwe"] else 0) + (1 if r["linea"] else 0)
    )
    r["registro"] = registro
    return r


# --------------------------------------------------------------------------
# Markdown de sec-agent-matrix
# --------------------------------------------------------------------------

_ID = re.compile(r"^[A-Z]{1,4}-\d{1,4}$")
_UBICACION = re.compile(r"([^\s`:,|()]+?):(\d+)")


def _celdas(linea: str) -> list[str]:
    linea = linea.strip().replace("\\|", "\u0000")
    if linea.startswith("|"):
        linea = linea[1:]
    if linea.endswith("|"):
        linea = linea[:-1]
    return [c.strip().replace("\u0000", "|") for c in linea.split("|")]


def _columna(cabecera: list[str], patron: str) -> int | None:
    for i, celda in enumerate(cabecera):
        if re.search(patron, celda, re.IGNORECASE):
            return i
    return None


def parsear_markdown(texto: str, fuente: str) -> list[dict]:
    registros: list[dict] = []
    titulo_seccion = ""
    cabecera: list[str] | None = None
    for linea in texto.replace("\r\n", "\n").split("\n"):
        plano = linea.strip()
        if plano.startswith("#"):
            titulo_seccion = plano.lstrip("#").strip()
            cabecera = None
            continue
        if not plano.startswith("|"):
            cabecera = None
            continue
        celdas = _celdas(plano)
        if all(re.fullmatch(r":?-{2,}:?", c) for c in celdas if c):
            continue
        if cabecera is None:
            if any(c.strip().lower() == "id" for c in celdas):
                cabecera = celdas
            continue
        col_id = _columna(cabecera, r"^\s*id\s*$")
        if col_id is None or col_id >= len(celdas):
            continue
        ident = celdas[col_id].strip("`* ")
        if not _ID.match(ident):
            continue
        fila = {cabecera[i]: celdas[i] for i in range(min(len(cabecera), len(celdas)))}
        col_ubic = _columna(cabecera, r"l[ií]ne|file|archivo|ubicaci|location|componente|ruta|path")
        col_desc = _columna(cabecera, r"descrip|t[ií]tulo|title|vulnerab|hallazgo|finding|amenaza|threat")
        col_cwe = _columna(cabecera, r"cwe")
        col_sev = _columna(cabecera, r"severi")
        col_cvss = _columna(cabecera, r"cvss")
        col_estado = _columna(cabecera, r"estado|status|veredicto|verdict")

        def celda(i):
            return celdas[i] if i is not None and i < len(celdas) else ""

        r = _base(fuente, "sec-agent-matrix")
        r["id"] = ident
        r["titulo"] = celda(col_desc).replace("`", "")
        match = _UBICACION.search(celda(col_ubic)) if col_ubic is not None else None
        if match:
            r["archivo"] = normalizar_ruta(match.group(1))
            r["linea"] = _entero(match.group(2)) if r["archivo"] else None
        r["cwe"] = _cwe(celda(col_cwe)) or _cwe(" ".join(celdas))
        r["clase"] = clasificar(" ".join(celdas), r["cwe"])
        r["severidad"] = _severidad(celda(col_sev)) or _severidad(celda(col_cvss))
        contexto_rechazo = bool(
            re.search(r"descart|discard|false\s+positive|falsos?\s+positivos?|rechazad|rejected", titulo_seccion, re.IGNORECASE)
        )
        if col_estado is not None and celda(col_estado):
            r["veredicto"] = _veredicto(celda(col_estado), por_contexto=False)
        else:
            r["veredicto"] = "rejected" if contexto_rechazo else "unverified"
        r["puntaje_evidencia"] = (
            _BASE_PUNTAJE.get(r["veredicto"], 0) + (1 if r["cwe"] else 0) + (1 if r["linea"] else 0)
        )
        r["registro"] = fila
        registros.append(r)
    return registros


# --------------------------------------------------------------------------
# Carga
# --------------------------------------------------------------------------


def etiqueta_de(ruta: Path) -> str:
    return ruta.parent.name if ruta.name == "findings.json" and ruta.parent.name else ruta.stem


def _leer(ruta: Path) -> str:
    try:
        if ruta.stat().st_size > MAX_BYTES:
            raise ErrorHallazgos(f"{ruta}: supera {MAX_BYTES} bytes")
        return ruta.read_text(encoding="utf-8")
    except OSError as exc:
        raise ErrorHallazgos(f"{ruta}: no se pudo leer ({exc.strerror})") from exc
    except UnicodeDecodeError as exc:
        raise ErrorHallazgos(f"{ruta}: no es UTF-8") from exc


def cargar_con_fuentes(ruta: Path, etiqueta: str | None = None) -> tuple[list[dict], list[str]]:
    ruta = Path(ruta)
    fuente = etiqueta or etiqueta_de(ruta)
    texto = _leer(ruta)
    if ruta.suffix.lower() in (".md", ".markdown"):
        return parsear_markdown(texto, fuente), [fuente]
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise ErrorHallazgos(f"{ruta}: JSON inválido ({exc.msg}, línea {exc.lineno})") from exc
    if isinstance(datos, dict) and datos.get("formato") == FORMATO_UNIDO:
        hallazgos = datos.get("hallazgos")
        if not isinstance(hallazgos, list):
            raise ErrorHallazgos(f"{ruta}: unión sin lista de hallazgos")
        return [dict(h) for h in hallazgos if isinstance(h, dict)], list(datos.get("fuentes") or [fuente])
    if not isinstance(datos, list):
        raise ErrorHallazgos(f"{ruta}: se esperaba una lista de hallazgos o una unión")
    registros = []
    for registro in datos:
        if not isinstance(registro, dict):
            raise ErrorHallazgos(f"{ruta}: cada hallazgo debe ser un objeto")
        if "verdict" in registro and ("fingerprint" in registro or "trace" in registro):
            registros.append(normalizar_cloudflare(registro, fuente))
        else:
            registros.append(normalizar_simple(registro, fuente))
    return registros, [fuente]


def cargar(ruta: Path, etiqueta: str | None = None) -> list[dict]:
    return cargar_con_fuentes(ruta, etiqueta)[0]


# --------------------------------------------------------------------------
# unir
# --------------------------------------------------------------------------


def misma_ruta(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def _mismo(a: dict, b: dict, tolerancia: int) -> bool:
    if set(a.get("huellas") or []) & set(b.get("huellas") or []):
        return True
    if a["clase"] != b["clase"] or not misma_ruta(a["archivo"], b["archivo"]):
        return False
    if a["linea"] is None and b["linea"] is None:
        return True
    if a["linea"] is None or b["linea"] is None:
        return False
    return abs(a["linea"] - b["linea"]) <= tolerancia


def _mejor(registros: list[dict]) -> dict:
    return max(
        enumerate(registros),
        key=lambda par: (
            par[1].get("puntaje_evidencia", 0),
            _RANGO_VEREDICTO.get(par[1].get("veredicto"), 0),
            -par[0],
        ),
    )[1]


def _orden(r: dict) -> tuple:
    return (
        r["veredicto"] == "rejected",
        -_RANGO_SEV.get(r.get("severidad") or "", -1),
        -r.get("apariciones", 1),
        r.get("archivo") or "~",
        r.get("linea") or 0,
        r["clase"],
        r["id"],
    )


def unir_registros(listas: list[list[dict]], fuentes: list[str], tolerancia: int = 0) -> dict:
    registros = [r for lista in listas for r in lista]
    padre = list(range(len(registros)))

    def raiz(i: int) -> int:
        while padre[i] != i:
            padre[i] = padre[padre[i]]
            i = padre[i]
        return i

    for i in range(len(registros)):
        for j in range(i + 1, len(registros)):
            if _mismo(registros[i], registros[j], tolerancia):
                padre[raiz(j)] = raiz(i)

    grupos: dict[int, list[dict]] = {}
    for i, r in enumerate(registros):
        grupos.setdefault(raiz(i), []).append(r)

    unidos = []
    for miembros in grupos.values():
        mejor = dict(_mejor(miembros))
        # Completa lo que el mejor registro no trae (p. ej. la severidad que
        # asignó triage a un hallazgo que el SAST reportó sin ella). Un
        # needs_validation no recibe severidad: así lo define el motor.
        if not mejor.get("severidad") and mejor["veredicto"] in ("confirmed", "unverified"):
            sevs = [m["severidad"] for m in miembros if m.get("severidad") and m["veredicto"] != "rejected"]
            if sevs:
                mejor["severidad"] = max(sevs, key=lambda s: _RANGO_SEV[s])
        if not mejor.get("cwe"):
            mejor["cwe"] = next((m["cwe"] for m in miembros if m.get("cwe")), None)
        pasadas = sorted({p for m in miembros for p in (m.get("pasadas") or [m["fuente"]])})
        veredictos: dict[str, str] = {}
        for m in miembros:
            previos = m.get("veredictos") or {p: m["veredicto"] for p in (m.get("pasadas") or [m["fuente"]])}
            for fuente, veredicto in previos.items():
                actual = veredictos.get(fuente)
                if actual is None or _RANGO_VEREDICTO.get(veredicto, 0) > _RANGO_VEREDICTO.get(actual, 0):
                    veredictos[fuente] = veredicto
        ids = sorted({i for m in miembros for i in ([m["id"]] + list(m.get("ids_relacionados") or [])) if i})
        lineas = sorted({l for m in miembros for l in ([m["linea"]] + list(m.get("lineas") or [])) if l})
        mejor.update(
            {
                "pasadas": pasadas,
                "apariciones": len(pasadas),
                "veredictos": dict(sorted(veredictos.items())),
                # «unverified» (reporte sin verificar) no contradice a nadie.
                "discrepancia": len(set(veredictos.values()) - {"unverified"}) > 1,
                "ids_relacionados": ids,
                "huellas": sorted({h for m in miembros for h in (m.get("huellas") or [])}),
                "lineas": lineas,
            }
        )
        unidos.append(mejor)
    unidos.sort(key=_orden)
    return {
        "formato": FORMATO_UNIDO,
        "version": 1,
        "fuentes": sorted(set(fuentes)),
        "total_fuentes": len(set(fuentes)),
        "tolerancia_lineas": tolerancia,
        "hallazgos": unidos,
    }


def unir(rutas: list[Path], tolerancia: int = 0) -> dict:
    listas, fuentes = [], []
    for ruta in rutas:
        registros, etiquetas = cargar_con_fuentes(Path(ruta))
        listas.append(registros)
        fuentes.extend(etiquetas)
    return unir_registros(listas, fuentes, tolerancia)


# --------------------------------------------------------------------------
# sarif
# --------------------------------------------------------------------------


def _version() -> str:
    ruta = ROOT / "VERSION"
    return ruta.read_text(encoding="utf-8").strip() if ruta.is_file() else "0.0.0"


def _uri(archivo: str | None, prefijo: str) -> str | None:
    if not archivo:
        return None
    base = normalizar_ruta(prefijo) if prefijo else None
    if prefijo and base is None:
        raise ErrorHallazgos(f"prefijo inválido: {prefijo}")
    return f"{base}/{archivo}" if base else archivo


def _ubicacion_fisica(uri: str, linea: int | None, mensaje: str | None = None) -> dict:
    ubicacion: dict = {
        "physicalLocation": {
            "artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
            "region": {"startLine": linea or 1},
        }
    }
    if mensaje:
        ubicacion["message"] = {"text": mensaje}
    return ubicacion


def a_sarif(unido: dict, prefijo: str = "") -> dict:
    """SARIF 2.1.0 para GitHub code scanning; omite rechazados y sin ubicación."""
    hallazgos = [
        h for h in unido.get("hallazgos", []) if h.get("veredicto") != "rejected" and h.get("archivo")
    ]
    total = unido.get("total_fuentes") or 1
    clases = sorted({h["clase"] for h in hallazgos})
    reglas = []
    for clase in clases:
        nombre, descripcion, cwe = CLASES.get(clase, CLASES["other"])
        delos = [h for h in hallazgos if h["clase"] == clase]
        sevs = [h["severidad"] for h in delos if h.get("severidad")]
        propiedades: dict = {"tags": ["security"] + ([f"external/cwe/{cwe.lower()}"] if cwe else [])}
        propiedades["precision"] = "high" if all(h["veredicto"] == "confirmed" for h in delos) else "medium"
        if sevs:
            propiedades["security-severity"] = _SEV_NUM[max(sevs, key=lambda s: _RANGO_SEV[s])]
        reglas.append(
            {
                "id": f"secmatrix/{clase}",
                "name": nombre,
                "shortDescription": {"text": descripcion},
                "fullDescription": {"text": f"{descripcion} reported by sec-agent-matrix."},
                "help": {
                    "text": "Review the trace and evidence of the finding; fix at the last trusted decision point and add a regression test."
                },
                "properties": propiedades,
            }
        )
    indice = {r["id"]: i for i, r in enumerate(reglas)}

    resultados = []
    for h in hallazgos:
        uri = _uri(h["archivo"], prefijo)
        veredicto = h["veredicto"]
        sev = h.get("severidad")
        if veredicto == "needs_validation":
            nivel = "note"
        elif sev in ("critical", "high"):
            nivel = "error"
        elif sev in ("low", "informational"):
            nivel = "note"
        else:
            nivel = "warning"
        titulo = h.get("titulo") or h.get("descripcion") or h["id"] or h["clase"]
        mensaje = f"{titulo} [{veredicto}; {h.get('apariciones', 1)}/{total} passes]"
        huella = hashlib.sha256(f"{h['clase']}|{h['archivo']}|{h.get('linea') or 0}".encode()).hexdigest()
        resultado = {
            "ruleId": f"secmatrix/{h['clase']}",
            "ruleIndex": indice[f"secmatrix/{h['clase']}"],
            "level": nivel,
            "message": {"text": mensaje},
            "locations": [_ubicacion_fisica(uri, h.get("linea"))],
            "partialFingerprints": {"secmatrix/v1": huella},
            "properties": {
                "id": h["id"],
                "veredicto": veredicto,
                "apariciones": h.get("apariciones", 1),
                "pasadas": h.get("pasadas", []),
                "ids_relacionados": h.get("ids_relacionados", []),
            },
        }
        if h.get("cwe"):
            resultado["properties"]["cwe"] = h["cwe"]
        traza = (h.get("registro") or {}).get("trace") if isinstance(h.get("registro"), dict) else None
        if isinstance(traza, list):
            pasos = []
            for paso in traza:
                if not isinstance(paso, dict):
                    continue
                ruta = normalizar_ruta(paso.get("file"))
                if not ruta:
                    continue
                texto = f"{paso.get('kind', 'step')}: {paso.get('description', '')}".strip()
                pasos.append({"location": _ubicacion_fisica(_uri(ruta, prefijo), _entero(paso.get("line")), texto)})
            if len(pasos) >= 2:
                resultado["codeFlows"] = [{"threadFlows": [{"locations": pasos}]}]
        resultados.append(resultado)

    return {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "sec-agent-matrix",
                        "semanticVersion": _version(),
                        "rules": reglas,
                    }
                },
                "results": resultados,
            }
        ],
    }


# --------------------------------------------------------------------------
# recall
# --------------------------------------------------------------------------


def _coincide(h: dict, e: dict, tolerancia: int) -> bool:
    if h["clase"] not in (e.get("clases") or [e.get("clase")]):
        return False
    if not misma_ruta(h.get("archivo"), normalizar_ruta(e.get("archivo"))):
        return False
    lineas = e.get("lineas")
    if not lineas:
        return True
    if h.get("linea") is None:
        return False
    inicio, fin = lineas
    candidatas = set(h.get("lineas") or []) | {h["linea"]}
    return any(inicio - tolerancia <= l <= fin + tolerancia for l in candidatas)


def recall(unido: dict, ruta_esperados: Path, tolerancia: int = 2) -> dict:
    datos = json.loads(_leer(Path(ruta_esperados)))
    esperados = datos.get("esperados") if isinstance(datos, dict) else datos
    if not isinstance(esperados, list):
        raise ErrorHallazgos(f"{ruta_esperados}: falta la lista «esperados»")
    predicciones = [h for h in unido.get("hallazgos", []) if h.get("veredicto") != "rejected"]
    detalle, acertadas = [], set()
    for e in esperados:
        por = [i for i, h in enumerate(predicciones) if _coincide(h, e, tolerancia)]
        acertadas.update(por)
        detalle.append(
            {
                "id": e.get("id"),
                "requerido": e.get("requerido", True),
                "encontrado": bool(por),
                "por": [predicciones[i]["id"] for i in por],
            }
        )
    requeridos = [d for d in detalle if d["requerido"]]
    opcionales = [d for d in detalle if not d["requerido"]]
    encontrados = sum(1 for d in requeridos if d["encontrado"])
    return {
        "requeridos": len(requeridos),
        "encontrados": encontrados,
        "recall": round(encontrados / len(requeridos), 4) if requeridos else None,
        "predicciones": len(predicciones),
        "acertadas": len(acertadas),
        "precision": round(len(acertadas) / len(predicciones), 4) if predicciones else None,
        "faltantes": [d["id"] for d in requeridos if not d["encontrado"]],
        "opcionales": {"total": len(opcionales), "encontrados": sum(1 for d in opcionales if d["encontrado"])},
        "no_esperados": [predicciones[i]["id"] for i in range(len(predicciones)) if i not in acertadas],
        "detalle": detalle,
        "tolerancia_lineas": tolerancia,
    }


def _texto_recall(r: dict) -> str:
    def pct(valor):
        return "n/d" if valor is None else f"{valor * 100:.1f} %"

    lineas = [
        f"recall:    {pct(r['recall'])} ({r['encontrados']}/{r['requeridos']} requeridos)",
        f"precisión: {pct(r['precision'])} ({r['acertadas']}/{r['predicciones']} hallazgos no rechazados)",
        f"opcionales encontrados: {r['opcionales']['encontrados']}/{r['opcionales']['total']}",
    ]
    for d in r["detalle"]:
        marca = "OK  " if d["encontrado"] else "FALTA"
        extra = "" if d["requerido"] else " (opcional)"
        lineas.append(f"  {marca} {d['id']}{extra} {', '.join(d['por'])}".rstrip())
    if r["no_esperados"]:
        lineas.append("no esperados (revisar: pueden ser verdaderos fuera de la lista): " + ", ".join(r["no_esperados"]))
    return "\n".join(lineas)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def destino_permitido(salida: str) -> Path:
    """``-o`` solo escribe bajo ``./reports/`` (sin symlinks ni escapes).

    Así la herramienta respeta la autoridad de las Fases 1 y 2 ("solo
    lectura + reports/") y puede habilitarse a los agentes de solo lectura.
    Para otro destino, usa la salida estándar.
    """
    base = (Path.cwd() / "reports").resolve()
    crudo = Path(salida)
    if crudo.is_absolute() or ".." in crudo.parts or not crudo.parts or crudo.parts[0] != "reports":
        raise ErrorHallazgos(f"-o debe ser una ruta relativa bajo reports/: {salida}")
    destino = Path.cwd() / crudo
    if destino.is_symlink():
        raise ErrorHallazgos(f"-o apunta a un symlink: {salida} (la salida debe quedar bajo reports/)")
    padre = destino.parent.resolve()
    if padre != base and base not in padre.parents:
        raise ErrorHallazgos(f"-o sale de reports/ por un symlink: {salida}")
    return padre / destino.name


def _escribir(datos: dict, salida: str | None) -> None:
    texto = json.dumps(datos, indent=2, ensure_ascii=False) + "\n"
    if salida:
        destino = destino_permitido(salida)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto, encoding="utf-8")
    else:
        sys.stdout.write(texto)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hallazgos", description="Une, exporta a SARIF y mide hallazgos.")
    sub = parser.add_subparsers(dest="comando", required=True)

    p_unir = sub.add_parser("unir", help="une y deduplica varias pasadas o reportes")
    p_unir.add_argument("entradas", nargs="+")
    p_unir.add_argument("-o", "--salida")
    p_unir.add_argument("--tolerancia", type=int, default=0, help="líneas de diferencia aceptadas (0 = exacta)")

    p_sarif = sub.add_parser("sarif", help="exporta a SARIF 2.1.0 (GitHub code scanning)")
    p_sarif.add_argument("entradas", nargs="+")
    p_sarif.add_argument("-o", "--salida")
    p_sarif.add_argument("--tolerancia", type=int, default=0)
    p_sarif.add_argument("--prefijo", default="", help="ruta del objetivo dentro del repositorio")

    p_recall = sub.add_parser("recall", help="recall y precisión contra una lista esperada")
    p_recall.add_argument("entradas", nargs="+")
    p_recall.add_argument("--esperados", required=True)
    p_recall.add_argument("--tolerancia", type=int, default=2)
    p_recall.add_argument("--min-recall", type=float, default=None)
    p_recall.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.tolerancia < 0:
        parser.error("--tolerancia no puede ser negativa")
    try:
        if args.comando == "unir":
            _escribir(unir(args.entradas, args.tolerancia), args.salida)
            return 0
        if args.comando == "sarif":
            unido = unir(args.entradas, args.tolerancia)
            _escribir(a_sarif(unido, args.prefijo), args.salida)
            return 0
        unido = unir(args.entradas, 0)
        resultado = recall(unido, Path(args.esperados), args.tolerancia)
    except ErrorHallazgos as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"ERROR: {args.esperados}: JSON inválido ({exc.msg})", file=sys.stderr)
        return 1
    print(json.dumps(resultado, indent=2, ensure_ascii=False) if args.json else _texto_recall(resultado))
    if args.min_recall is not None and (resultado["recall"] or 0) < args.min_recall:
        print(f"ERROR: recall por debajo de {args.min_recall}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
