#!/usr/bin/env bash
# Inicializa el repositorio Git y hace el primer commit.
# Uso (desde la raíz del proyecto):  bash scripts/init_repo.sh
set -e

git init
git add .
git commit -m "Primer commit: deflicker time-lapse"
git branch -M main

echo ""
echo "Repositorio local listo."
echo "Ahora crea un repositorio VACIO en GitHub (sin README ni .gitignore) y ejecuta:"
echo ""
echo "  git remote add origin https://github.com/<usuario>/<repo>.git"
echo "  git push -u origin main"
echo ""
