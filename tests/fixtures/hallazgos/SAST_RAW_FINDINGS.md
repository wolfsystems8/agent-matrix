# Hallazgos SAST — demo-target

| ID | Archivo:línea | CWE | Descripción | Confianza | Remediación |
|----|---------------|-----|-------------|-----------|-------------|
| S-01 | `app.py:137` | CWE-89 | Concatenación de `username` en la consulta SQL | Alta | Consulta parametrizada |
| S-02 | `app.py:162` | CWE-639 | `/orders/<id>` no comprueba el propietario (IDOR) | Alta | Filtrar por usuario |
| S-03 | `app.py:191` | CWE-209 | El manejador de errores devuelve el traceback | Media | Mensaje genérico |

## Descartados

| ID | Archivo:línea | CWE | Descripción | Motivo |
|----|---------------|-----|-------------|--------|
| S-04 | `app.py:41` | CWE-798 | DSN con credenciales de prueba | Valores de prueba del sandbox |
