# Inicializa el repositorio Git y hace el primer commit.
# Uso (desde la raíz del proyecto, en PowerShell):  .\scripts\init_repo.ps1

git init
git add .
git commit -m "Primer commit: deflicker time-lapse"
git branch -M main

Write-Host ""
Write-Host "Repositorio local listo." -ForegroundColor Green
Write-Host "Ahora crea un repositorio VACIO en GitHub (sin README ni .gitignore) y ejecuta:"
Write-Host ""
Write-Host "  git remote add origin https://github.com/<usuario>/<repo>.git"
Write-Host "  git push -u origin main"
Write-Host ""
