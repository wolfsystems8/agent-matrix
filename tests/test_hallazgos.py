"""Pruebas de tools/hallazgos.py: unir, sarif y recall."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("hallazgos", ROOT / "tools" / "hallazgos.py")
hallazgos = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = hallazgos
SPEC.loader.exec_module(hallazgos)

FIX = ROOT / "tests" / "fixtures" / "hallazgos"
RUN1 = FIX / "run-1" / "findings.json"
RUN2 = FIX / "run-2" / "findings.json"
SAST = FIX / "SAST_RAW_FINDINGS.md"
BENCH = ROOT / "tests" / "bench" / "demo-target.json"
VENDOR = ROOT / "core" / "vendor" / "cloudflare-security-audit"
NODE = shutil.which("node")


def por_clave(registros: list[dict]) -> dict[tuple, dict]:
    return {(r["archivo"], r["linea"], r["clase"]): r for r in registros}


class TestCargar(unittest.TestCase):
    def test_cloudflare_usa_el_sumidero_de_la_traza(self) -> None:
        registros = hallazgos.cargar(RUN1)
        self.assertEqual(len(registros), 3)
        sqli = next(r for r in registros if r["id"] == "demo:login:sql-concatenation")
        self.assertEqual(sqli["origen"], "cloudflare")
        self.assertEqual(sqli["fuente"], "run-1")
        self.assertEqual((sqli["archivo"], sqli["linea"]), ("app.py", 137))
        self.assertEqual(sqli["clase"], "sqli")
        self.assertEqual(sqli["veredicto"], "confirmed")
        self.assertEqual(sqli["severidad"], "critical")
        nv = next(r for r in registros if r["veredicto"] == "needs_validation")
        self.assertIsNone(nv["severidad"])
        self.assertEqual(nv["clase"], "info-disclosure")

    def test_markdown_de_sec_agent_matrix_en_espanol(self) -> None:
        registros = hallazgos.cargar(SAST)
        ids = {r["id"]: r for r in registros}
        self.assertEqual(set(ids), {"S-01", "S-02", "S-03", "S-04"})
        self.assertEqual(ids["S-01"]["origen"], "sec-agent-matrix")
        self.assertEqual((ids["S-01"]["archivo"], ids["S-01"]["linea"]), ("app.py", 137))
        self.assertEqual(ids["S-01"]["cwe"], "CWE-89")
        self.assertEqual(ids["S-01"]["clase"], "sqli")
        self.assertEqual(ids["S-02"]["clase"], "access-control")
        self.assertEqual(ids["S-03"]["clase"], "verbose-error")
        self.assertEqual(ids["S-01"]["veredicto"], "unverified")
        # La tabla bajo «Descartados» se marca como rechazada.
        self.assertEqual(ids["S-04"]["veredicto"], "rejected")

    def test_markdown_con_estado_y_severidad(self) -> None:
        texto = (
            "| ID | Componente / línea | Vulnerabilidad (CWE) | Severidad | Estado |\n"
            "|----|----|----|----|----|\n"
            "| V-01 | `web/api/v1/[[path]].js:10-13` | Falta de límite (CWE-770) | Media | Confirmado |\n"
            "| V-02 | `src/a.py:5` | XSS reflejado | **Alta** | Falso positivo |\n"
        )
        registros = hallazgos.parsear_markdown(texto, "md")
        v1, v2 = registros
        self.assertEqual((v1["archivo"], v1["linea"]), ("web/api/v1/[[path]].js", 10))
        self.assertEqual(v1["clase"], "resource-exhaustion")
        self.assertEqual(v1["severidad"], "medium")
        self.assertEqual(v1["veredicto"], "confirmed")
        self.assertEqual(v2["severidad"], "high")
        self.assertEqual(v2["veredicto"], "rejected")

    def test_json_simple_de_sec_agent_matrix(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="hallazgos-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        ruta = tmp / "simple.json"
        ruta.write_text(
            json.dumps([{"id": "V-01", "archivo": "./src/db.js", "linea": 88, "cwe": "CWE-89", "titulo": "SQLi"}]),
            encoding="utf-8",
        )
        (registro,) = hallazgos.cargar(ruta)
        self.assertEqual((registro["archivo"], registro["linea"], registro["clase"]), ("src/db.js", 88, "sqli"))

    def test_clasificar(self) -> None:
        casos = {
            ("CWE-78", ""): "command-injection",
            ("", "Path traversal in download"): "path-traversal",
            ("", "Server-side request forgery via webhook URL"): "ssrf",
            ("", "Contraseñas en texto plano"): "weak-crypto",
            ("", "IDOR on invoices"): "access-control",
            ("", "algo sin pistas"): "other",
        }
        for (cwe, texto), esperado in casos.items():
            self.assertEqual(hallazgos.clasificar(texto, cwe or None), esperado, texto or cwe)

    def test_rechaza_rutas_inseguras_como_ubicacion(self) -> None:
        self.assertIsNone(hallazgos.normalizar_ruta("/etc/passwd"))
        self.assertIsNone(hallazgos.normalizar_ruta("../fuera.py"))
        self.assertEqual(hallazgos.normalizar_ruta("/src/app.py"), "app.py")
        self.assertEqual(hallazgos.normalizar_ruta("`./web\\a.js`"), "web/a.js")


class TestUnir(unittest.TestCase):
    def test_deduplica_por_archivo_linea_y_clase(self) -> None:
        unido = hallazgos.unir([RUN1, RUN2, SAST])
        self.assertEqual(unido["total_fuentes"], 3)
        registros = por_clave(unido["hallazgos"])
        sqli = registros[("app.py", 137, "sqli")]
        self.assertEqual(sqli["apariciones"], 3)
        self.assertEqual(sqli["pasadas"], ["SAST_RAW_FINDINGS", "run-1", "run-2"])
        self.assertIn("S-01", sqli["ids_relacionados"])
        # Conserva la mejor evidencia: la traza completa de run-1.
        self.assertEqual(sqli["fuente"], "run-1")
        self.assertEqual(len(sqli["registro"]["trace"]), 3)
        # Confirmado en dos pasadas y sin verificar en el SAST: no es discrepancia.
        self.assertFalse(sqli["discrepancia"])
        self.assertEqual(registros[("app.py", 152, "xss")]["apariciones"], 1)
        self.assertEqual(registros[("app.py", 162, "access-control")]["apariciones"], 1)

    def test_completa_la_severidad_desde_otro_reporte(self) -> None:
        sast = hallazgos.normalizar_simple({"id": "S-01", "archivo": "x.py", "linea": 3, "cwe": "CWE-89"}, "sast")
        triage = hallazgos.normalizar_simple(
            {"id": "V-01", "archivo": "x.py", "linea": 3, "cwe": "CWE-89", "severidad": "Alta"}, "triage"
        )
        (unido,) = hallazgos.unir_registros([[sast], [triage]], ["sast", "triage"])["hallazgos"]
        self.assertEqual(unido["severidad"], "high")
        self.assertEqual(sorted(unido["ids_relacionados"]), ["S-01", "V-01"])

    def test_needs_validation_no_recibe_severidad(self) -> None:
        nv = next(r for r in hallazgos.cargar(RUN1) if r["veredicto"] == "needs_validation")
        otro = hallazgos.normalizar_simple(
            {"id": "V-09", "archivo": "app.py", "linea": 179, "clase": "info-disclosure", "severidad": "Alta"}, "triage"
        )
        (unido,) = hallazgos.unir_registros([[nv], [otro]], ["run-1", "triage"])["hallazgos"]
        self.assertEqual(unido["veredicto"], "needs_validation")
        self.assertIsNone(unido["severidad"])
        self.assertEqual(unido["apariciones"], 2)

    def test_misma_linea_distinta_clase_no_se_une(self) -> None:
        a = hallazgos.normalizar_simple({"id": "A", "archivo": "x.py", "linea": 3, "clase": "sqli"}, "a")
        b = hallazgos.normalizar_simple({"id": "B", "archivo": "x.py", "linea": 3, "clase": "xss"}, "b")
        unido = hallazgos.unir_registros([[a], [b]], ["a", "b"])
        self.assertEqual(len(unido["hallazgos"]), 2)

    def test_tolerancia_de_lineas(self) -> None:
        a = hallazgos.normalizar_simple({"id": "A", "archivo": "x.py", "linea": 10, "clase": "sqli"}, "a")
        b = hallazgos.normalizar_simple({"id": "B", "archivo": "x.py", "linea": 12, "clase": "sqli"}, "b")
        self.assertEqual(len(hallazgos.unir_registros([[a], [b]], ["a", "b"])["hallazgos"]), 2)
        self.assertEqual(
            len(hallazgos.unir_registros([[a], [b]], ["a", "b"], tolerancia=2)["hallazgos"]), 1
        )

    def test_marca_discrepancia_de_veredictos(self) -> None:
        unido = hallazgos.unir([RUN1, RUN2])
        salud = por_clave(unido["hallazgos"])[("app.py", 184, "other")]
        self.assertTrue(salud["discrepancia"])
        self.assertEqual(sorted(salud["veredictos"].values()), ["confirmed", "rejected"])

    def test_se_puede_volver_a_unir_una_union(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="hallazgos-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        primera = tmp / "unidos.json"
        primera.write_text(json.dumps(hallazgos.unir([RUN1, RUN2])), encoding="utf-8")
        unido = hallazgos.unir([primera, SAST])
        sqli = por_clave(unido["hallazgos"])[("app.py", 137, "sqli")]
        self.assertEqual(sqli["apariciones"], 3)

    def test_salida_determinista(self) -> None:
        self.assertEqual(
            json.dumps(hallazgos.unir([RUN1, RUN2, SAST])),
            json.dumps(hallazgos.unir([RUN1, RUN2, SAST])),
        )


class TestSarif(unittest.TestCase):
    NIVELES = {"none", "note", "warning", "error"}

    def setUp(self) -> None:
        self.sarif = hallazgos.a_sarif(hallazgos.unir([RUN1, RUN2, SAST]))

    def test_estructura_sarif_2_1_0(self) -> None:
        sarif = json.loads(json.dumps(self.sarif))
        self.assertEqual(sarif["version"], "2.1.0")
        self.assertIn("sarif-2.1.0", sarif["$schema"])
        self.assertEqual(len(sarif["runs"]), 1)
        run = sarif["runs"][0]
        driver = run["tool"]["driver"]
        self.assertEqual(driver["name"], "sec-agent-matrix")
        self.assertRegex(driver["semanticVersion"], r"^\d+\.\d+\.\d+$")
        reglas = driver["rules"]
        ids = [r["id"] for r in reglas]
        self.assertEqual(len(ids), len(set(ids)))
        for regla in reglas:
            self.assertTrue(regla["shortDescription"]["text"])
            self.assertIn("security", regla["properties"]["tags"])
            if "security-severity" in regla["properties"]:
                float(regla["properties"]["security-severity"])
        self.assertTrue(run["results"])
        for resultado in run["results"]:
            self.assertEqual(reglas[resultado["ruleIndex"]]["id"], resultado["ruleId"])
            self.assertIn(resultado["level"], self.NIVELES)
            self.assertTrue(resultado["message"]["text"])
            self.assertTrue(resultado["partialFingerprints"])
            for ubicacion in resultado["locations"]:
                fisica = ubicacion["physicalLocation"]
                uri = fisica["artifactLocation"]["uri"]
                self.assertFalse(uri.startswith("/"))
                self.assertNotIn("..", uri.split("/"))
                self.assertGreaterEqual(fisica["region"]["startLine"], 1)
            for flujo in resultado.get("codeFlows", []):
                for hilo in flujo["threadFlows"]:
                    self.assertTrue(hilo["locations"])

    def test_excluye_rechazados_y_niveles(self) -> None:
        resultados = self.sarif["runs"][0]["results"]
        ids = {r["properties"]["id"] for r in resultados}
        self.assertNotIn("S-04", ids)
        por_id = {r["properties"]["id"]: r for r in resultados}
        self.assertEqual(por_id["demo:login:sql-concatenation"]["level"], "error")
        self.assertEqual(por_id["demo:debug-config:environment-exposure"]["level"], "note")
        self.assertIn("codeFlows", por_id["demo:login:sql-concatenation"])
        self.assertEqual(por_id["demo:login:sql-concatenation"]["properties"]["apariciones"], 3)

    def test_huella_estable_entre_ejecuciones(self) -> None:
        otra = hallazgos.a_sarif(hallazgos.unir([RUN1, RUN2, SAST]))
        self.assertEqual(self.sarif, otra)

    def test_prefijo_de_ruta(self) -> None:
        sarif = hallazgos.a_sarif(hallazgos.unir([RUN1]), prefijo="core/sandbox/demo-target")
        uris = {
            r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in sarif["runs"][0]["results"]
        }
        self.assertEqual(uris, {"core/sandbox/demo-target/app.py"})


class TestRecall(unittest.TestCase):
    def test_lista_esperada_del_demo_target_es_coherente(self) -> None:
        bench = json.loads(BENCH.read_text(encoding="utf-8"))
        objetivo = ROOT / bench["objetivo"]
        clases = set(hallazgos.CLASES)
        for esperado in bench["esperados"]:
            archivo = objetivo / esperado["archivo"]
            self.assertTrue(archivo.is_file(), esperado["id"])
            self.assertTrue(set(esperado["clases"]) <= clases, esperado["id"])
            if esperado["lineas"]:
                inicio, fin = esperado["lineas"]
                total = len(archivo.read_text(encoding="utf-8").splitlines())
                self.assertTrue(1 <= inicio <= fin <= total, esperado["id"])
        # Cada marca «VULNERABLE A PROPÓSITO» del demo cae en un esperado requerido.
        app = (objetivo / "app.py").read_text(encoding="utf-8").splitlines()
        marcas = [i for i, linea in enumerate(app, 1) if "VULNERABLE A PROPÓSITO" in linea]
        self.assertEqual(len(marcas), 5)
        rangos = [e["lineas"] for e in bench["esperados"] if e["requerido"] and e["lineas"]]
        for marca in marcas:
            self.assertTrue(any(i <= marca <= f for i, f in rangos), f"línea {marca} sin esperado")

    def test_recall_y_precision(self) -> None:
        resultado = hallazgos.recall(hallazgos.unir([RUN1, RUN2, SAST]), BENCH)
        # Encontrados: SQLi, XSS, IDOR, debug/config y traceback = 5 de 5 requeridos.
        self.assertEqual(resultado["requeridos"], 5)
        self.assertEqual(resultado["encontrados"], 5)
        self.assertEqual(resultado["recall"], 1.0)
        # Predicciones no rechazadas: sqli, xss, idor, debug, traceback, health (confirmado en run-2).
        self.assertEqual(resultado["predicciones"], 6)
        self.assertAlmostEqual(resultado["precision"], 5 / 6, places=4)
        self.assertEqual(resultado["faltantes"], [])

    def test_recall_parcial_de_una_pasada(self) -> None:
        resultado = hallazgos.recall(hallazgos.unir([RUN2]), BENCH)
        self.assertEqual(resultado["encontrados"], 2)  # SQLi y XSS
        self.assertAlmostEqual(resultado["recall"], 0.4)
        self.assertEqual(sorted(resultado["faltantes"]), ["DT-03", "DT-04", "DT-05"])

    def test_cli_min_recall(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                hallazgos.main(["recall", str(RUN2), "--esperados", str(BENCH), "--min-recall", "0.3"]), 0
            )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                hallazgos.main(["recall", str(RUN2), "--esperados", str(BENCH), "--min-recall", "0.9"]), 1
            )


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="hallazgos-cli-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def en_tmp(self) -> None:
        previo = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, previo)

    def test_unir_y_sarif_a_archivo(self) -> None:
        self.en_tmp()
        (self.tmp / "reports" / "eng").mkdir(parents=True)
        unidos = Path("reports/eng/unidos.json")
        sarif = Path("reports/eng/resultado.sarif")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hallazgos.main(["unir", str(RUN1), str(RUN2), "-o", str(unidos)]), 0)
            self.assertEqual(hallazgos.main(["sarif", str(unidos), "-o", str(sarif)]), 0)
        datos = json.loads((self.tmp / sarif).read_text(encoding="utf-8"))
        self.assertEqual(datos["version"], "2.1.0")

    def test_salida_solo_dentro_de_reports(self) -> None:
        # Los agentes de solo lectura pueden usar la herramienta: -o no escribe fuera de reports/.
        self.en_tmp()
        (self.tmp / "reports").mkdir()
        for destino in ("fuera.json", "reports/../fuera.json", str(self.tmp / "fuera.json"), "src/reports/x.json"):
            stderr = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                self.assertEqual(hallazgos.main(["unir", str(RUN1), "-o", destino]), 1, destino)
            self.assertIn("reports/", stderr.getvalue())
        self.assertFalse((self.tmp / "fuera.json").exists())
        enlace = self.tmp / "reports" / "enlace.json"
        enlace.symlink_to(self.tmp / "fuera.json")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(hallazgos.main(["unir", str(RUN1), "-o", "reports/enlace.json"]), 1)
        self.assertFalse((self.tmp / "fuera.json").exists())

    def test_error_claro_con_entrada_invalida(self) -> None:
        malo = self.tmp / "malo.json"
        malo.write_text("{no es json", encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            self.assertEqual(hallazgos.main(["unir", str(malo)]), 1)
        self.assertIn("malo.json", stderr.getvalue())


@unittest.skipUnless(NODE, "node no está disponible")
class TestFixturesContraValidadorCloudflare(unittest.TestCase):
    """Los fixtures cumplen el contrato real de findings.json del motor."""

    def test_fixtures_validos(self) -> None:
        for ruta in (RUN1, RUN2):
            resultado = subprocess.run(
                [NODE, str(VENDOR / "validate-findings.cjs"), str(ruta)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
            self.assertTrue(re.search(r"PASS", resultado.stdout), resultado.stdout)


if __name__ == "__main__":
    unittest.main()
