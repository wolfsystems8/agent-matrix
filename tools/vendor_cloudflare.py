#!/usr/bin/env python3
"""Vendoriza el motor de auditoría de Cloudflare en ``core/vendor/``.

Copia literal de ``skills/security-audit/`` (más ``LICENSE``) desde un clon
local de https://github.com/cloudflare/security-audit-skill, fijada a un
commit, y escribe ``ORIGEN.md`` con el repositorio, el commit, la fecha, la
licencia y el SHA-256 de cada archivo copiado.

Reglas de la cadena de suministro:

- Se lee el contenido del **commit** con plumbing de git (``ls-tree`` y
  ``cat-file``), no el árbol de trabajo del clon, y sin objetos de reemplazo.
- Se rechazan commits con menos de 14 días (la fecha más reciente entre autor
  y committer, contra hoy).
- Se rechazan symlinks, submódulos y rutas raras dentro de la skill.
- ``--verificar`` comprueba que ``core/vendor/`` coincide byte a byte con los
  hashes de ``ORIGEN.md``; ``secmatrix.py validate`` usa la misma función.

Uso:
    python3 tools/vendor_cloudflare.py --repo /ruta/al/clon --commit <sha>
    python3 tools/vendor_cloudflare.py --verificar

Sin dependencias: solo la biblioteca estándar y el binario ``git`` (este
último solo para copiar, no para verificar).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
DESTINO = "core/vendor/cloudflare-security-audit"
RUTA_SKILL = "skills/security-audit"
URL_POR_DEFECTO = "https://github.com/cloudflare/security-audit-skill.git"
DIAS_MINIMOS = 14
ORIGEN = "ORIGEN.md"
MAX_ARCHIVOS = 200
MAX_BYTES = 10 * 1024 * 1024
MODOS_REGULARES = {"100644": 0o644, "100755": 0o755}

_FILA_HASH = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`([0-9a-f]{64})`\s*\|\s*$")
_FILA_CAMPO = re.compile(r"^\|\s*([^|`]+?)\s*\|\s*`([^`]*)`")


class ErrorVendor(Exception):
    """Error de vendorización o de verificación."""


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    """Ejecuta git de solo lectura sobre el clon, sin hooks ni fsmonitor."""
    if shutil.which("git") is None:
        raise ErrorVendor("git no está disponible")
    env = dict(os.environ)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"  # nada de `git replace` alterando blobs
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    cmd = [
        "git",
        "-C",
        str(repo),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
    ]
    result = subprocess.run(cmd, capture_output=True, env=env, check=False)
    if result.returncode != 0:
        detalle = result.stderr.decode("utf-8", "replace").strip()
        raise ErrorVendor(f"git {' '.join(args)} falló: {detalle}")
    return result.stdout


def _sin_credenciales(url: str) -> str:
    """Quita usuario y contraseña de una URL para no copiarlos a ORIGEN.md."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return url
    if partes.username or partes.password:
        host = partes.hostname or ""
        if partes.port:
            host = f"{host}:{partes.port}"
        return urlunsplit((partes.scheme, host, partes.path, partes.query, partes.fragment))
    return url


def _ruta_segura(relativa: str) -> bool:
    if not relativa or relativa.startswith("/") or "\\" in relativa:
        return False
    partes = PurePosixPath(relativa).parts
    return all(p not in ("", ".", "..") for p in partes) and relativa == "/".join(partes)


# --------------------------------------------------------------------------
# Lectura del commit
# --------------------------------------------------------------------------


def info_commit(repo: Path, ref: str) -> dict:
    """SHA completo y fechas del commit ``ref``."""
    if ref.startswith("-"):
        raise ErrorVendor(f"referencia inválida: {ref}")
    try:
        sha = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()
    except ErrorVendor as exc:
        raise ErrorVendor(f"el commit {ref} no existe en {repo}") from exc
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ErrorVendor(f"el commit {ref} no existe en {repo}")
    salida = _git(repo, "show", "-s", "--format=%at%n%ct%n%cI", sha).decode().split("\n")
    autor, committer, fecha_iso = int(salida[0]), int(salida[1]), salida[2].strip()
    # Cuenta la fecha más reciente: un autor antiguo no hace viejo un commit nuevo.
    marca = max(autor, committer)
    return {
        "commit": sha,
        "fecha": fecha_iso,
        "fecha_utc": dt.datetime.fromtimestamp(marca, tz=dt.timezone.utc).date(),
    }


def comprobar_antiguedad(fecha_commit: dt.date, hoy: dt.date) -> int:
    dias = (hoy - fecha_commit).days
    if dias < DIAS_MINIMOS:
        raise ErrorVendor(
            f"el commit tiene {dias} día(s); la regla exige al menos {DIAS_MINIMOS} "
            "días de antigüedad antes de vendorizarlo"
        )
    return dias


def _listar(repo: Path, sha: str, ruta: str) -> list[tuple[str, str, str]]:
    """(ruta, modo, oid) de cada entrada bajo ``ruta`` en el commit."""
    salida = _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, "--", ruta)
    entradas = []
    for registro in salida.split(b"\0"):
        if not registro:
            continue
        cabecera, _, nombre = registro.partition(b"\t")
        modo, tipo, oid = cabecera.decode().split(" ")
        entradas.append((nombre.decode("utf-8"), modo, oid, tipo))
    resultado = []
    for nombre, modo, oid, tipo in entradas:
        if tipo != "blob" or modo not in MODOS_REGULARES:
            raise ErrorVendor(
                f"entrada no regular en el commit (symlink o submódulo): {nombre} ({modo})"
            )
        resultado.append((nombre, modo, oid))
    return resultado


def leer_commit(repo: Path, sha: str) -> dict[str, tuple[bytes, int]]:
    """Archivos a vendorizar: la skill completa más el LICENSE de la raíz."""
    archivos: dict[str, tuple[bytes, int]] = {}
    prefijo = RUTA_SKILL + "/"
    entradas = _listar(repo, sha, RUTA_SKILL)
    if not entradas:
        raise ErrorVendor(f"el commit {sha[:12]} no contiene {RUTA_SKILL}/")
    for nombre, modo, oid in entradas:
        if not nombre.startswith(prefijo):
            raise ErrorVendor(f"ruta inesperada en el commit: {nombre}")
        relativa = nombre[len(prefijo) :]
        if not _ruta_segura(relativa) or relativa in (ORIGEN, "LICENSE"):
            raise ErrorVendor(f"ruta no permitida dentro de la skill: {nombre}")
        archivos[relativa] = (_git(repo, "cat-file", "blob", oid), MODOS_REGULARES[modo])
    licencia = _listar(repo, sha, "LICENSE")
    if len(licencia) != 1 or licencia[0][0] != "LICENSE":
        raise ErrorVendor(f"el commit {sha[:12]} no tiene LICENSE en la raíz")
    archivos["LICENSE"] = (_git(repo, "cat-file", "blob", licencia[0][2]), 0o644)
    if len(archivos) > MAX_ARCHIVOS:
        raise ErrorVendor(f"demasiados archivos ({len(archivos)} > {MAX_ARCHIVOS})")
    total = sum(len(datos) for datos, _ in archivos.values())
    if total > MAX_BYTES:
        raise ErrorVendor(f"la copia pesa demasiado ({total} bytes > {MAX_BYTES})")
    return archivos


# --------------------------------------------------------------------------
# ORIGEN.md
# --------------------------------------------------------------------------


def _licencia(datos: bytes) -> str:
    lineas = [l.strip() for l in datos.decode("utf-8", "replace").splitlines() if l.strip()]
    nombre = "MIT" if lineas and lineas[0].lower() == "mit license" else (lineas[0] if lineas else "?")
    copyright_ = next((l for l in lineas if l.lower().startswith("copyright")), "")
    return f"{nombre} ({copyright_})" if copyright_ else nombre


def renderizar_origen(meta: dict, hashes: dict[str, str]) -> str:
    licencia = meta.get("licencia", "MIT")
    filas = "\n".join(f"| `{nombre}` | `{hashes[nombre]}` |" for nombre in sorted(hashes))
    return f"""# Origen del motor de Cloudflare

Copia literal y sin modificar de `{meta['ruta']}/` (más su `LICENSE`) de un
repositorio de terceros. **No edites estos archivos.** Para actualizarlos:

```bash
python3 tools/vendor_cloudflare.py --repo <clon local> --commit <sha>
python3 tools/vendor_cloudflare.py --verificar
```

La herramienta lee el contenido del commit (no el árbol de trabajo), rechaza
commits con menos de {DIAS_MINIMOS} días y reescribe este archivo. `secmatrix.py
validate` falla si un archivo de esta carpeta no coincide con su hash.

| Campo | Valor |
|-------|-------|
| Repositorio | `{meta['url']}` |
| Ruta de origen | `{meta['ruta']}/` |
| Commit | `{meta['commit']}` |
| Fecha del commit | `{meta['fecha']}` |
| Licencia | `{licencia}` |
| Antigüedad mínima | `{DIAS_MINIMOS} días` |

## Archivos copiados (SHA-256)

| Archivo | SHA-256 |
|---------|---------|
{filas}
"""


def leer_hashes(texto: str) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for linea in texto.splitlines():
        match = _FILA_HASH.match(linea.strip())
        if match:
            hashes[match.group(1)] = match.group(2)
    return hashes


def leer_campos(texto: str) -> dict[str, str]:
    campos: dict[str, str] = {}
    for linea in texto.splitlines():
        match = _FILA_CAMPO.match(linea.strip())
        if match:
            campos[match.group(1).strip()] = match.group(2)
    return campos


# --------------------------------------------------------------------------
# Operaciones
# --------------------------------------------------------------------------


def vendorizar(
    repo: Path,
    ref: str,
    raiz: Path = ROOT,
    hoy: dt.date | None = None,
    url: str | None = None,
) -> dict:
    """Copia la skill del commit ``ref`` a ``raiz/DESTINO`` y escribe ORIGEN.md."""
    repo = Path(repo).resolve()
    hoy = hoy or dt.date.today()
    info = info_commit(repo, ref)
    info["dias"] = comprobar_antiguedad(info["fecha_utc"], hoy)
    archivos = leer_commit(repo, info["commit"])

    if url is None:
        try:
            url = _git(repo, "config", "--get", "remote.origin.url").decode().strip()
        except ErrorVendor:
            url = ""
    url = _sin_credenciales(url or URL_POR_DEFECTO)

    meta = {
        "url": url,
        "ruta": RUTA_SKILL,
        "commit": info["commit"],
        "fecha": info["fecha"],
        "licencia": _licencia(archivos["LICENSE"][0]),
    }
    hashes = {nombre: sha256_bytes(datos) for nombre, (datos, _) in archivos.items()}

    destino = Path(raiz) / DESTINO
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.is_symlink():
        raise ErrorVendor(f"{destino} es un symlink; abortando")
    temporal = Path(tempfile.mkdtemp(prefix=".vendor-", dir=destino.parent))
    try:
        for nombre, (datos, modo) in sorted(archivos.items()):
            objetivo = temporal / nombre
            objetivo.parent.mkdir(parents=True, exist_ok=True)
            objetivo.write_bytes(datos)
            os.chmod(objetivo, modo)
        (temporal / ORIGEN).write_text(renderizar_origen(meta, hashes), encoding="utf-8")
        os.chmod(temporal, 0o755)
        anterior = None
        if destino.exists():
            anterior = Path(tempfile.mkdtemp(prefix=".vendor-old-", dir=destino.parent))
            anterior.rmdir()
            destino.rename(anterior)
        temporal.rename(destino)
        if anterior is not None:
            shutil.rmtree(anterior)
    except BaseException:
        shutil.rmtree(temporal, ignore_errors=True)
        raise
    info["archivos"] = sorted(hashes)
    info["url"] = url
    return info


def verificar(raiz: Path = ROOT) -> list[str]:
    """Errores de integridad de la copia vendorizada (lista vacía = OK)."""
    destino = Path(raiz) / DESTINO
    if not destino.is_dir() or destino.is_symlink():
        return [f"falta la copia vendorizada en {DESTINO}"]
    origen = destino / ORIGEN
    if not origen.is_file() or origen.is_symlink():
        return [f"falta {DESTINO}/{ORIGEN}"]
    texto = origen.read_text(encoding="utf-8")
    errores: list[str] = []
    campos = leer_campos(texto)
    if not re.fullmatch(r"[0-9a-f]{40}", campos.get("Commit", "")):
        errores.append(f"{DESTINO}/{ORIGEN}: falta el commit completo (40 hex)")
    hashes = leer_hashes(texto)
    if not hashes:
        errores.append(f"{DESTINO}/{ORIGEN}: no lista archivos con SHA-256")

    presentes: set[str] = set()
    for actual, dirs, nombres in os.walk(destino, followlinks=False):
        for nombre in sorted(dirs + nombres):
            ruta = Path(actual) / nombre
            relativa = ruta.relative_to(destino).as_posix()
            if ruta.is_symlink():
                errores.append(f"{DESTINO}/{relativa}: symlink no permitido en la copia vendorizada")
                continue
            if ruta.is_dir() or relativa == ORIGEN:
                continue
            presentes.add(relativa)

    for relativa in sorted(presentes - set(hashes)):
        errores.append(f"{DESTINO}/{relativa}: archivo no registrado en {ORIGEN}")
    for relativa in sorted(set(hashes) - presentes):
        if not (destino / relativa).is_symlink():
            errores.append(f"{DESTINO}/{relativa}: falta (registrado en {ORIGEN})")
    for relativa in sorted(presentes & set(hashes)):
        if sha256_bytes((destino / relativa).read_bytes()) != hashes[relativa]:
            errores.append(
                f"{DESTINO}/{relativa}: el SHA-256 no coincide con {ORIGEN} "
                "(no edites la copia; revendoriza con tools/vendor_cloudflare.py)"
            )
    return errores


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None, hoy: dt.date | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vendor_cloudflare",
        description="Vendoriza o verifica el motor de auditoría de Cloudflare en core/vendor/.",
    )
    parser.add_argument("--repo", help="clon local de cloudflare/security-audit-skill")
    parser.add_argument("--commit", help="SHA del commit a copiar (mínimo 14 días de antigüedad)")
    parser.add_argument("--url", help="URL pública del repositorio para ORIGEN.md")
    parser.add_argument("--verificar", action="store_true", help="solo comprobar los hashes")
    parser.add_argument("--raiz", default=str(ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    raiz = Path(args.raiz)

    if args.verificar:
        errores = verificar(raiz)
        if errores:
            for error in errores:
                print(f"ERROR: {error}", file=sys.stderr)
            return 1
        campos = leer_campos((raiz / DESTINO / ORIGEN).read_text(encoding="utf-8"))
        total = len(leer_hashes((raiz / DESTINO / ORIGEN).read_text(encoding="utf-8")))
        print(f"verificar: OK — {total} archivos coinciden con {ORIGEN} (commit {campos['Commit'][:12]})")
        return 0

    if not args.repo or not args.commit:
        parser.error("indica --repo y --commit, o usa --verificar")
    try:
        info = vendorizar(Path(args.repo), args.commit, raiz, hoy=hoy, url=args.url)
    except ErrorVendor as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(
        f"vendor: OK — {len(info['archivos'])} archivos de {info['commit'][:12]} "
        f"({info['fecha']}, {info['dias']} días) en {DESTINO}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
