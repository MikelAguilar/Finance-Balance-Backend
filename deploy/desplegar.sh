#!/usr/bin/env bash
# Despliega en la VM la versión indicada. Lo ejecuta GitHub Actions por SSH, como el usuario deploy,
# después de copiar a esta carpeta docker-compose.yml, docker-compose.prod.yml y gateway/Caddyfile:
#
#   printf '%s' "$TOKEN" | bash /srv/finance-balance/desplegar.sh <commit> <usuario-de-github>
#
# El token es el temporal de GitHub Actions (caduca al terminar el job) y llega por la entrada
# estándar, así no aparece en la lista de procesos de la VM. Tras descargar las imágenes se cierra la
# sesión de GHCR: en la VM no queda ninguna credencial.
#
# Es idempotente: repetirlo con el mismo commit deja todo igual. Con un commit viejo, vuelve a esa
# versión (las imágenes de cada commit siguen en GHCR).
set -euo pipefail

IMAGE_TAG=${1:?Falta el commit a desplegar}
REGISTRY_USER=${2:?Falta el usuario de GitHub}
APP_DIR=/srv/finance-balance

if [[ ! $IMAGE_TAG =~ ^[0-9a-f]{40}$ ]]; then
    echo "El commit debe ser un SHA completo de 40 caracteres: $IMAGE_TAG" >&2
    exit 1
fi

cd "$APP_DIR"

# El commit queda en .env: así los comandos a mano (docker compose ps, logs…) saben qué versión corre.
if grep -q '^IMAGE_TAG=' .env; then
    sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$IMAGE_TAG/" .env
else
    echo "IMAGE_TAG=$IMAGE_TAG" >> .env
fi

compose=(docker compose -f docker-compose.yml -f docker-compose.prod.yml)

docker login ghcr.io --username "$REGISTRY_USER" --password-stdin
trap 'docker logout ghcr.io >/dev/null' EXIT
"${compose[@]}" pull
docker logout ghcr.io >/dev/null
trap - EXIT

# Las migraciones se aplican solas: cada servicio corre alembic upgrade head antes de arrancar.
"${compose[@]}" up -d --wait --wait-timeout 300 --remove-orphans

# Caddy lee el Caddyfile solo al arrancar (y con admin off no se recarga en caliente). Compose no
# reinicia el gateway si su imagen no cambió, así que se reinicia aquí cuando cambia el Caddyfile.
# La huella guardada dice cuál está cargado; la primera vez no existe y se reinicia también.
huella_nueva=$(sha256sum gateway/Caddyfile | cut -d' ' -f1)
if [[ $huella_nueva != "$(cat gateway/.cargado 2>/dev/null || true)" ]]; then
    echo "El Caddyfile cambió: se reinicia el gateway."
    "${compose[@]}" restart gateway
    echo "$huella_nueva" > gateway/.cargado
fi
"${compose[@]}" ps

# Imágenes que ningún contenedor usa (versiones anteriores): el disco es de 30 GB.
docker image prune -af

echo "Desplegado $IMAGE_TAG."
