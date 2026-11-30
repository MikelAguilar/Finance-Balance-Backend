<#
Corre el backend en Windows sin Docker: PostgreSQL instalado en la PC, los servicios con el .venv y
el gateway con Caddy. Las direcciones son las mismas que con Docker:
  http://localhost:8000/auth/docs    y    http://localhost:8000/finance/docs

Una sola vez, para crear el usuario y la base que dice .env (psql te pide la clave de postgres):
  .\tools\correr-local.ps1 -CrearBase
Cada vez que quieras levantar todo (se detiene con Ctrl+C):
  .\tools\correr-local.ps1
#>
param([switch]$CrearBase)

$ErrorActionPreference = 'Stop'
$raiz = Split-Path $PSScriptRoot -Parent
Set-Location $raiz

if (-not (Test-Path .env)) { throw 'Falta .env en la carpeta backend: cópialo de .env.example y complétalo.' }
$cfg = @{}
foreach ($linea in Get-Content .env) {
    if ($linea -match '^\s*([A-Z_]+)=(.*)$') { $cfg[$Matches[1]] = $Matches[2].Trim() }
}

if ($CrearBase) {
    $psql = Join-Path $env:ProgramFiles 'PostgreSQL\16\bin\psql.exe'
    if (-not (Test-Path $psql)) { throw "No encuentro $psql. Instala PostgreSQL 16 (ver README)." }
    # Se puede repetir: crea solo lo que falta y deja la clave del usuario igual a la de .env.
    $sql = @'
SELECT format('CREATE ROLE %I LOGIN', :'usuario') WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'usuario')\gexec
SELECT format('ALTER ROLE %I PASSWORD %L', :'usuario', :'clave')\gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'base', :'usuario') WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'base')\gexec
'@
    $sql | & $psql -U postgres -h localhost -v ON_ERROR_STOP=1 -q `
        -v "usuario=$($cfg.POSTGRES_USER)" -v "clave=$($cfg.POSTGRES_PASSWORD)" -v "base=$($cfg.POSTGRES_DB)" -f -
    if ($LASTEXITCODE -ne 0) { throw 'psql falló: revisa el mensaje de arriba.' }
    Write-Host "Base $($cfg.POSTGRES_DB) lista para el usuario $($cfg.POSTGRES_USER)."
    return
}

# Siempre con python -m: el Control inteligente de aplicaciones de Windows bloquea los lanzadores sin
# firma que pip crea en .venv\Scripts (alembic.exe, uvicorn.exe); python.exe sí está firmado.
$python = Join-Path $raiz '.venv\Scripts\python.exe'
$caddy = (Get-Command caddy -ErrorAction SilentlyContinue).Source
if (-not $caddy) { throw 'No encuentro caddy. Instálalo con: winget install --id CaddyServer.Caddy -e (y abre otra terminal).' }

# El mismo control bloquea piezas compiladas de SQLAlchemy (_row_cy.pyd). Si pasa, se reinstala la misma
# versión en Python puro, solo en este .venv (uv.lock no cambia; un uv sync la vuelve a compilada).
# Con 'Stop', PowerShell 5.1 convierte en error cualquier línea de stderr redirigida: aquí se relaja.
$ErrorActionPreference = 'Continue'
& $python -c 'import sqlalchemy.engine' 2>$null
$sqlalchemyCarga = $LASTEXITCODE -eq 0
$ErrorActionPreference = 'Stop'
if (-not $sqlalchemyCarga) {
    $version = & $python -c "import importlib.metadata as m; print(m.version('sqlalchemy'))"
    Write-Host "Windows bloqueó SQLAlchemy compilado: reinstalando $version en Python puro..."
    $env:DISABLE_SQLALCHEMY_CEXT = '1'
    & $python -m pip install -q --force-reinstall --no-deps --no-binary sqlalchemy "sqlalchemy==$version"
    if ($LASTEXITCODE -ne 0) { throw 'No se pudo reinstalar SQLAlchemy: revisa el mensaje de arriba.' }
}

foreach ($servicio in 'auth', 'finance') {
    & $python -m alembic -c "services/$servicio/alembic.ini" upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Las migraciones de $servicio fallaron: ¿corriste -CrearBase y está encendido PostgreSQL?" }
}

$servicios = @(
    @{ Nombre = 'auth'; Modulo = 'auth_service.main:create_app'; Puerto = 8001 },
    @{ Nombre = 'finance'; Modulo = 'finance_service.main:create_app'; Puerto = 8002 }
)
$procesos = @()
try {
    foreach ($s in $servicios) {
        $procesos += Start-Process $python -NoNewWindow -PassThru -ArgumentList @(
            '-m', 'uvicorn', $s.Modulo, '--factory', '--host', '127.0.0.1', '--port', $s.Puerto, '--root-path', "/$($s.Nombre)")
    }
    foreach ($s in $servicios) {
        $listo = $false
        for ($i = 0; $i -lt 30 -and -not $listo; $i++) {
            try { $listo = (Invoke-WebRequest "http://127.0.0.1:$($s.Puerto)/health" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 }
            catch { Start-Sleep -Seconds 1 }
        }
        if (-not $listo) { throw "$($s.Nombre) no respondió en el puerto $($s.Puerto) tras 30 s." }
    }

    $env:SITE_ADDRESS = ':8000'
    $env:AUTH_UPSTREAM = 'localhost:8001'
    $env:FINANCE_UPSTREAM = 'localhost:8002'
    # El Swagger único (http://localhost:8000/docs) es la página gateway/docs/index.html.
    $env:DOCS_DIR = Join-Path $raiz 'gateway\docs'
    Write-Host 'Listo: Swagger con todo en http://localhost:8000/docs (Ctrl+C para detener).'
    & $caddy run --config gateway/Caddyfile --adapter caddyfile
}
finally {
    $procesos | Where-Object { -not $_.HasExited } | Stop-Process -Force
}
