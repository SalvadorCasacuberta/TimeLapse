# Deflicker Time-lapse · RAW + JPEG

Corrige los saltos de luminosidad de un time-lapse en el que la exposición ha
ido cambiando (amanecer / atardecer disparando con exposición variable, el
clásico *holy grail*). Mide el brillo de cada fotograma, te deja definir la
curva de brillo objetivo y regenera el set de imágenes corregido, listo para
montar el vídeo.

Funciona con **RAW de Canon (.CR2)** y con **JPEG/PNG/TIFF**. Todo el cálculo
se hace en **luz lineal**, que es donde la corrección de exposición tiene
sentido físico.

---

## Instalación

Requiere Python 3.10+ y, para montar el vídeo, `ffmpeg` en el PATH (opcional).

Instala las dependencias directamente con pip (sin entorno virtual):

### Windows (PowerShell)

```powershell
python -m pip install -r requirements.txt
```

Si da un error de permisos al escribir en la instalación global, instala solo
para tu usuario:

```powershell
python -m pip install --user -r requirements.txt
```

(Si tienes el lanzador de Python, `py -m pip install -r requirements.txt`
también vale.)

### Linux / macOS

```bash
python3 -m pip install -r requirements.txt
# o, si hace falta:  python3 -m pip install --user -r requirements.txt
```

> Nota: instalar global o `--user` mezcla estas dependencias con las del resto
> de tu Python. Si en el futuro prefieres aislarlas, basta con crear un
> `.venv` y volver a instalar ahí; el `.gitignore` ya lo contempla.


## Ejecutar

```bash
python deflicker_timelapse.py
```

En VS Code basta con pulsar **F5** (configuración «Deflicker Time-lapse» ya
incluida en `.vscode/launch.json`).

---

## Flujo de trabajo

1. **Abrir carpeta de fotogramas.** Mezcla CR2 y JPEG sin problema; los ordena
   por nombre de fichero.
2. **Medir luminosidad.** Recorre todas las fotos y calcula el brillo en luz
   lineal (los RAW a media resolución para ir rápido). Dibuja la curva medida,
   con sus saltos.
3. **Definir la curva objetivo**, en uno de dos modos:
   - **Deflicker (mantener arco):** suaviza la curva real con el control de
     suavizado. Conserva la transición natural del cielo pero elimina los
     escalones de exposición.
   - **Rampa (inicio → fin):** eliges el brillo inicial y el final y se
     interpola entre ambos. La interpolación es en *stops* (log2), que es
     perceptualmente uniforme.
4. **Previsualizar** cualquier fotograma con la corrección aplicada (casilla
   para comparar con el original).
5. **Generar set corregido** (PNG 8 bits para vídeo, o TIFF 16 bits si luego
   vas a etalonar) y, opcionalmente, **montar el vídeo** con ffmpeg.

---

## Notas técnicas

- **Espacio lineal.** El RAW entra lineal directo de LibRaw (gamma 1, sin
  auto-bright, balance de blancos de cámara). El JPEG se linealiza quitando la
  gamma sRGB, se corrige y se vuelve a codificar al guardar. Mismo motor,
  distinta entrada/salida.
- **Medida robusta.** El brillo de cada foto es la **mediana** de la luminancia
  (Rec.709), con exclusión opcional del N % de píxeles más brillantes, para que
  el disco solar o un destello no oscurezcan el fotograma entero.
- **Rolloff de altas luces** (parámetro *knee* < 1.0): comprime suavemente las
  luces al subir mucho la ganancia de un fotograma oscuro. Con JPEG hace más
  falta que con RAW, porque el JPEG casi no tiene margen arriba.

---

## Inicializar Git y subir a GitHub

Hay scripts de ayuda en `scripts/`:

```powershell
# Windows
.\scripts\init_repo.ps1
```
```bash
# Linux / macOS
bash scripts/init_repo.sh
```

O a mano:

```bash
git init
git add .
git commit -m "Primer commit: deflicker time-lapse"
git branch -M main
git remote add origin https://github.com/<usuario>/<repo>.git
git push -u origin main
```

Crea primero el repositorio **vacío** en GitHub (sin README ni .gitignore, ya
los tienes aquí). El `.gitignore` ya excluye el entorno virtual y el material
de vídeo pesado para que no acabe en el repo por accidente.

---

## Pendiente (siguiente versión)

- **ROI de medición** dibujable, para medir sólo el cielo e ignorar el horizonte.
- **Keyframes intermedios** en el modo rampa (el motor ya los soporta:
  `build_target_stops` acepta una lista de keyframes; falta el editor visual).

## Licencia

MIT — ver `LICENSE`. Si el repo es privado y de uso interno, puedes borrar el
fichero sin más.
