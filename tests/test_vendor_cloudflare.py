"""Pruebas de tools/vendor_cloudflare.py (cadena de suministro del motor)."""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "vendor_cloudflare", ROOT / "tools" / "vendor_cloudflare.py"
)
vendor = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = vendor
SPEC.loader.exec_module(vendor)

GIT = shutil.which("git")
FECHA_COMMIT = "2026-09-14T20:28:54+01:00"


def git(repo: Path, *args: str, fecha: str = FECHA_COMMIT) -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(repo),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Prueba",
        "GIT_AUTHOR_EMAIL": "prueba@example.test",
        "GIT_COMMITTER_NAME": "Prueba",
        "GIT_COMMITTER_EMAIL": "prueba@example.test",
        "GIT_AUTHOR_DATE": fecha,
        "GIT_COMMITTER_DATE": fecha,
    }
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return result.stdout.strip()


@unittest.skipUnless(GIT, "git no está disponible")
class TestVendorizar(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vendor-cf-"))
        self.repo = self.tmp / "repo"
        skill = self.repo / "skills" / "security-audit"
        skill.mkdir(parents=True)
        (self.repo / "LICENSE").write_text("MIT License\n\nCopyright (c) Prueba\n", encoding="utf-8")
        (self.repo / "README.md").write_text("no se copia\n", encoding="utf-8")
        (skill / "SKILL.md").write_text("---\nname: security-audit\n---\n# Skill\n", encoding="utf-8")
        (skill / "report-schema.json").write_text('{"type": "array"}\n', encoding="utf-8")
        (skill / "validate-findings.cjs").write_text("// validador\n", encoding="utf-8")
        os.chmod(skill / "validate-findings.cjs", 0o755)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "inicial")
        self.sha = git(self.repo, "rev-parse", "HEAD")
        self.root = self.tmp / "toolkit"
        self.root.mkdir()
        self.hoy = dt.date(2026, 12, 10)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def destino(self) -> Path:
        return self.root / vendor.DESTINO

    def test_copia_skill_y_licencia_con_origen(self) -> None:
        info = vendor.vendorizar(
            self.repo, self.sha[:7], self.root, hoy=self.hoy, url="https://example.test/repo.git"
        )
        self.assertEqual(info["commit"], self.sha)
        copiados = sorted(p.name for p in self.destino().iterdir())
        self.assertEqual(
            copiados,
            ["LICENSE", "ORIGEN.md", "SKILL.md", "report-schema.json", "validate-findings.cjs"],
        )
        self.assertEqual(
            (self.destino() / "SKILL.md").read_text(encoding="utf-8"),
            "---\nname: security-audit\n---\n# Skill\n",
        )
        self.assertTrue(os.access(self.destino() / "validate-findings.cjs", os.X_OK))
        origen = (self.destino() / "ORIGEN.md").read_text(encoding="utf-8")
        self.assertIn(self.sha, origen)
        self.assertIn("https://example.test/repo.git", origen)
        self.assertIn("2026-09-14", origen)
        self.assertIn("MIT", origen)
        hashes = vendor.leer_hashes(origen)
        self.assertEqual(
            set(hashes), {"LICENSE", "SKILL.md", "report-schema.json", "validate-findings.cjs"}
        )
        self.assertEqual(vendor.verificar(self.root), [])

    def test_rechaza_commit_con_menos_de_14_dias(self) -> None:
        hoy = dt.date(2026, 9, 27)  # 13 días después del commit
        with self.assertRaises(vendor.ErrorVendor) as ctx:
            vendor.vendorizar(self.repo, self.sha, self.root, hoy=hoy)
        self.assertIn("14", str(ctx.exception))
        self.assertFalse(self.destino().exists())

    def test_acepta_commit_con_14_dias_justos(self) -> None:
        vendor.vendorizar(self.repo, self.sha, self.root, hoy=dt.date(2026, 9, 28))
        self.assertEqual(vendor.verificar(self.root), [])

    def test_usa_la_fecha_mas_reciente_de_autor_y_committer(self) -> None:
        skill = self.repo / "skills" / "security-audit"
        (skill / "SKILL.md").write_text("cambiado\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        # Autor antiguo, pero el commit entró hace 2 días: cuenta la fecha nueva.
        env_fecha = "2026-12-08T10:00:00+00:00"
        subprocess.run(
            ["git", "-C", str(self.repo), "commit", "-q", "-m", "reciente"],
            env={
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(self.repo),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "Prueba",
                "GIT_AUTHOR_EMAIL": "prueba@example.test",
                "GIT_COMMITTER_NAME": "Prueba",
                "GIT_COMMITTER_EMAIL": "prueba@example.test",
                "GIT_AUTHOR_DATE": "2025-01-01T00:00:00+00:00",
                "GIT_COMMITTER_DATE": env_fecha,
            },
            check=True,
            capture_output=True,
        )
        with self.assertRaises(vendor.ErrorVendor):
            vendor.vendorizar(self.repo, "HEAD", self.root, hoy=self.hoy)

    def test_copia_el_contenido_del_commit_no_el_arbol_de_trabajo(self) -> None:
        (self.repo / "skills" / "security-audit" / "SKILL.md").write_text(
            "modificado sin commit\n", encoding="utf-8"
        )
        (self.repo / "skills" / "security-audit" / "extra.md").write_text("x\n", encoding="utf-8")
        vendor.vendorizar(self.repo, self.sha, self.root, hoy=self.hoy)
        self.assertIn("# Skill", (self.destino() / "SKILL.md").read_text(encoding="utf-8"))
        self.assertFalse((self.destino() / "extra.md").exists())

    def test_rechaza_symlinks_en_el_commit(self) -> None:
        skill = self.repo / "skills" / "security-audit"
        (skill / "enlace.md").symlink_to("/etc/passwd")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "symlink")
        with self.assertRaises(vendor.ErrorVendor) as ctx:
            vendor.vendorizar(self.repo, "HEAD", self.root, hoy=self.hoy)
        self.assertIn("enlace.md", str(ctx.exception))
        self.assertFalse(self.destino().exists())

    def test_rechaza_commit_inexistente(self) -> None:
        with self.assertRaises(vendor.ErrorVendor):
            vendor.vendorizar(self.repo, "0" * 40, self.root, hoy=self.hoy)

    def test_reemplaza_una_copia_anterior_sin_dejar_restos(self) -> None:
        self.destino().mkdir(parents=True)
        (self.destino() / "VIEJO.md").write_text("resto\n", encoding="utf-8")
        vendor.vendorizar(self.repo, self.sha, self.root, hoy=self.hoy)
        self.assertFalse((self.destino() / "VIEJO.md").exists())
        self.assertEqual(vendor.verificar(self.root), [])

    def test_cli_rechaza_commit_reciente(self) -> None:
        reciente = git(self.repo, "rev-parse", "HEAD")
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            code = vendor.main(
                ["--repo", str(self.repo), "--commit", reciente, "--raiz", str(self.root)],
                hoy=dt.date(2026, 9, 20),
            )
        self.assertEqual(code, 1)
        self.assertIn("14", stderr.getvalue())

    def test_cli_verificar(self) -> None:
        vendor.vendorizar(self.repo, self.sha, self.root, hoy=self.hoy)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(vendor.main(["--verificar", "--raiz", str(self.root)]), 0)
        (self.destino() / "SKILL.md").write_text("alterado\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(vendor.main(["--verificar", "--raiz", str(self.root)]), 1)


class TestVerificar(unittest.TestCase):
    """La verificación no necesita git: solo compara hashes."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="vendor-verif-"))
        self.dir = self.root / vendor.DESTINO
        self.dir.mkdir(parents=True)
        archivos = {"SKILL.md": b"# Skill\n", "LICENSE": b"MIT\n"}
        for nombre, datos in archivos.items():
            (self.dir / nombre).write_bytes(datos)
        meta = {
            "url": "https://example.test/repo.git",
            "commit": "a" * 40,
            "fecha": "2026-09-14T20:28:54+01:00",
            "ruta": vendor.RUTA_SKILL,
        }
        (self.dir / "ORIGEN.md").write_text(
            vendor.renderizar_origen(meta, {k: vendor.sha256_bytes(v) for k, v in archivos.items()}),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_copia_intacta(self) -> None:
        self.assertEqual(vendor.verificar(self.root), [])

    def test_detecta_archivo_modificado(self) -> None:
        (self.dir / "SKILL.md").write_bytes(b"# Skill alterada\n")
        errores = vendor.verificar(self.root)
        self.assertTrue(any("SKILL.md" in e for e in errores), errores)

    def test_detecta_archivo_agregado(self) -> None:
        (self.dir / "nuevo.md").write_bytes(b"x\n")
        errores = vendor.verificar(self.root)
        self.assertTrue(any("nuevo.md" in e for e in errores), errores)

    def test_detecta_archivo_faltante(self) -> None:
        (self.dir / "LICENSE").unlink()
        errores = vendor.verificar(self.root)
        self.assertTrue(any("LICENSE" in e for e in errores), errores)

    def test_detecta_symlink(self) -> None:
        (self.dir / "SKILL.md").unlink()
        (self.dir / "SKILL.md").symlink_to(self.dir / "LICENSE")
        errores = vendor.verificar(self.root)
        self.assertTrue(any("SKILL.md" in e for e in errores), errores)

    def test_detecta_origen_sin_commit(self) -> None:
        texto = (self.dir / "ORIGEN.md").read_text(encoding="utf-8").replace("a" * 40, "falso")
        (self.dir / "ORIGEN.md").write_text(texto, encoding="utf-8")
        self.assertTrue(vendor.verificar(self.root))

    def test_detecta_directorio_ausente(self) -> None:
        shutil.rmtree(self.dir)
        self.assertTrue(vendor.verificar(self.root))


if __name__ == "__main__":
    unittest.main()
