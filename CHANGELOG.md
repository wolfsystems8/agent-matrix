# Changelog

Todos los cambios relevantes de este proyecto. El formato sigue
[Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y el proyecto usa
[versionado semántico](https://semver.org/lang/es/).

## [0.2.0] — sin publicar

### Agregado

- **Motor de Cloudflare.** Copia literal de la skill `security-audit` de
  Cloudflare (MIT) en `core/vendor/cloudflare-security-audit/`, fijada al
  commit `c1c8a8c1471069fb0e188eeaff69b8e8db6564a8` (2026-09-14), con su
  `LICENSE` y `ORIGEN.md` (repositorio, commit, fecha, licencia y SHA-256 de
  cada archivo).
- **Skill `source-vuln-hunting`** (fase 1): motor de búsqueda en el código que
  sigue el *Full audit mode* de Cloudflare con alcance desde
  `ENGAGEMENT_SCOPE.md`, salida en
  `reports/<engagement>/motor-cloudflare/run-<N>/`, validadores `.cjs`, fase 1
  solo sobre el código, dos pasadas independientes para objetivos de riesgo
  alto, modo guía para preguntas puntuales y modo diff.
- **Agente `finding-verifier`** (fase 1, read-only, entre `triage-master` y
  `risk-assessor`): intenta refutar cada hallazgo de cualquier fuente con
  contexto fresco y devuelve confirmado, necesita validación o rechazado con
  motivo en `FINDING_VERIFICATION.md`.
- **Comando `/sec-diff`**: revisión de solo los cambios entre dos refs de git
  (PR), con los mismos agentes, alcance = archivos del diff y sus llamadores
  directos, y salida SARIF.
- **`tools/hallazgos.py`**: `unir` (deduplica pasadas y reportes por
  fingerprint o archivo + línea + clase, conserva la mejor evidencia, cuenta
  apariciones y marca veredictos en conflicto), `sarif` (SARIF 2.1.0 para
  GitHub code scanning) y `recall` (recall y precisión contra una lista
  esperada).
- **`tests/bench/demo-target.json`**: lista esperada con las vulnerabilidades
  sembradas en `core/sandbox/demo-target`.
- **`tools/vendor_cloudflare.py`**: vendoriza el motor desde un clon local
  leyendo el commit con plumbing de git y rechaza commits con menos de 14 días,
  symlinks y submódulos; `--verificar` compara la copia con `ORIGEN.md`.
- Token `{{TOOLS}}` en las skills y copia de `hallazgos.py` y
  `vendor_cloudflare.py` a `.sec-agent-matrix/tools/` al instalar.

### Cambiado

- La fase 1 del pipeline pasa a ser: motor + `sast-auditor` y especialistas →
  `triage-master` → `finding-verifier` → ITIL → riesgos → Gate 1, que solo
  muestra hallazgos que sobrevivieron a la verificación. El cierre ofrece
  exportar SARIF.
- `audit-program-lead` decide el motor, su perfil y si hacen falta dos
  pasadas; `security-task-router` enruta búsquedas profundas al motor y las
  dudas de falso positivo a `finding-verifier`.
- `triage-master` consolida los fingerprints del motor y aplica los veredictos
  del verificador; `risk-assessor` excluye los rechazados.
- En OpenCode, los agentes read-only pueden ejecutar solo los validadores
  vendorizados, `vendor_cloudflare.py --verificar` y `hallazgos.py`.

### Seguridad

- `secmatrix.py validate` falla si un archivo de `core/vendor/` no coincide
  con su hash en `ORIGEN.md`, e `install` se niega a instalar una copia
  alterada.
- `hallazgos.py -o` solo escribe bajo `./reports/` (sin symlinks ni rutas que
  escapen), para respetar la autoridad de solo lectura de las fases 1 y 2.

## [0.1.0]

Primera versión: 21 agentes, 19 skills y 7 comandos generados desde `core/`
para Claude Code, Cursor, Codex y OpenCode, con sandbox Docker aislado, gates
humanos y cierre verificable.
