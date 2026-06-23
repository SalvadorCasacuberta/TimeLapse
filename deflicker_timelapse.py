#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Deflicker / Holy Grail para time-lapses
========================================
Corrige los saltos de luminosidad entre fotogramas de un time-lapse en el que
la exposición ha ido cambiando (p. ej. amanecer / atardecer disparando con
exposición variable). Funciona con RAW de Canon (.CR2) y con JPEG/PNG.

Idea del algoritmo (todo en LUZ LINEAL):
  1. Mide el brillo representativo de cada foto (mediana robusta).
  2. Construye una curva OBJETIVO de brillo:
       - Modo "Deflicker": suaviza la curva medida -> mantiene el arco natural
         del amanecer/atardecer pero elimina los saltos.
       - Modo "Rampa": tú eliges brillo inicial y final; se interpola en STOPS
         (log2), que es perceptualmente uniforme.
  3. Para cada foto aplica ganancia = objetivo_i / medido_i en espacio lineal.
  4. Exporta el set corregido (8 o 16 bits) y, opcionalmente, monta el vídeo
     con ffmpeg.

Dependencias:
    pip install PySide6 numpy rawpy opencv-python matplotlib
ffmpeg debe estar en el PATH para generar el vídeo (opcional).

El motor de cálculo (parte superior del fichero) sólo depende de numpy, así que
es testeable de forma aislada. Qt / matplotlib / rawpy / cv2 se importan de
forma perezosa.
"""

import os
import sys
import glob
import subprocess
import numpy as np

# Extensiones RAW reconocidas (se decodifican con rawpy/LibRaw)
RAW_EXTS = {".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".rw2", ".orf", ".pef"}
LDR_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}

EPS = 1e-6


# ----------------------------------------------------------------------------
#  NÚCLEO DE CÁLCULO (sólo numpy)
# ----------------------------------------------------------------------------

def srgb_to_linear(x):
    """sRGB [0,1] -> luz lineal [0,1]."""
    x = np.asarray(x, dtype=np.float32)
    a = 0.055
    return np.where(x <= 0.04045, x / 12.92, np.power((x + a) / (1 + a), 2.4))


def linear_to_srgb(x):
    """Luz lineal [0,1] -> sRGB [0,1] (con clip)."""
    x = np.clip(np.asarray(x, dtype=np.float32), 0.0, 1.0)
    a = 0.055
    return np.where(x <= 0.0031308, x * 12.92, (1 + a) * np.power(x, 1 / 2.4) - a)


def luminance(rgb_linear):
    """Luminancia Rec.709 a partir de RGB lineal (HxWx3)."""
    r = rgb_linear[..., 0]; g = rgb_linear[..., 1]; b = rgb_linear[..., 2]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def measure_brightness(lum, roi=None, exclude_top_pct=0.0):
    """
    Brillo representativo de un fotograma (escalar, lineal).
    Usa la MEDIANA -> robusta frente al disco solar o destellos puntuales.
    roi = (x, y, w, h) en píxeles, opcional.
    exclude_top_pct: descarta ese % de píxeles más brillantes antes de medir.
    """
    if roi is not None:
        x, y, w, h = roi
        lum = lum[y:y + h, x:x + w]
    v = lum.reshape(-1)
    if exclude_top_pct and exclude_top_pct > 0:
        thr = np.percentile(v, 100.0 - exclude_top_pct)
        v = v[v <= thr]
        if v.size == 0:
            v = lum.reshape(-1)
    return float(np.median(v))


def moving_average(x, win):
    """Media móvil con padding reflejado. win en nº de fotogramas (impar)."""
    x = np.asarray(x, dtype=np.float64)
    win = int(win)
    if win <= 1 or x.size == 0:
        return x.copy()
    if win % 2 == 0:
        win += 1
    pad = win // 2
    xp = np.pad(x, pad, mode="reflect")
    k = np.ones(win) / win
    return np.convolve(xp, k, mode="valid")


def measured_stops(measured):
    """Brillo lineal por fotograma -> stops (log2). Robusto a ceros."""
    return np.log2(np.maximum(np.asarray(measured, dtype=np.float64), EPS))


def build_target_stops(measured, mode="deflicker", smoothing=15,
                       start_stop=None, end_stop=None, keyframes=None):
    """
    Devuelve la curva OBJETIVO en stops, fotograma a fotograma.

    mode == "deflicker": suaviza la curva medida (mantiene el arco real).
    mode == "ramp":      interpola entre keyframes (lista de (idx, stop)).
                         Si no hay keyframes usa (0, start_stop) y (n-1, end_stop).
    """
    s = measured_stops(measured)
    n = s.size
    idx = np.arange(n)

    if mode == "deflicker":
        return moving_average(s, smoothing)

    if mode == "ramp":
        if keyframes and len(keyframes) >= 2:
            kf = sorted(keyframes, key=lambda k: k[0])
            xs = [k[0] for k in kf]
            ys = [k[1] for k in kf]
        else:
            a = start_stop if start_stop is not None else float(s[0])
            b = end_stop if end_stop is not None else float(s[-1])
            xs = [0, n - 1]
            ys = [a, b]
        return np.interp(idx, xs, ys).astype(np.float64)

    raise ValueError(f"modo desconocido: {mode}")


def gains_from_target(measured, target_stops):
    """Ganancia LINEAL multiplicativa por fotograma = 2^(objetivo - medido)."""
    s = measured_stops(measured)
    return np.power(2.0, np.asarray(target_stops, dtype=np.float64) - s)


def soft_clip_highlights(linear_rgb, knee=0.85):
    """
    Rolloff suave de altas luces para evitar clipping duro tras subir ganancia.
    Por debajo de 'knee' no toca nada; por encima comprime hacia 1.0.
    """
    x = np.asarray(linear_rgb, dtype=np.float32)
    if knee >= 1.0:
        return np.clip(x, 0.0, 1.0)
    out = x.copy()
    m = x > knee
    if np.any(m):
        t = (x[m] - knee) / (1.0 - knee)         # 0..inf
        out[m] = knee + (1.0 - knee) * (t / (1.0 + t))
    return np.clip(out, 0.0, 1.0)


def apply_gain(linear_rgb, gain, knee=1.0):
    """Aplica ganancia en lineal, rolloff opcional y devuelve lineal [0,1]."""
    out = linear_rgb * float(gain)
    if knee < 1.0:
        out = soft_clip_highlights(out, knee)
    else:
        out = np.clip(out, 0.0, 1.0)
    return out


# ----------------------------------------------------------------------------
#  ENTRADA / SALIDA DE IMÁGENES (rawpy / cv2 perezosos)
# ----------------------------------------------------------------------------

def is_raw(path):
    return os.path.splitext(path)[1].lower() in RAW_EXTS


def _read_ldr_srgb(path):
    """Lee JPEG/PNG/TIFF como float sRGB [0,1] (RGB)."""
    import cv2
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise IOError(f"No se pudo leer: {path}")
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
    else:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    if img.dtype == np.uint16:
        img = img.astype(np.float32) / 65535.0
    else:
        img = img.astype(np.float32) / 255.0
    return img


def _downscale(img, max_dim):
    if not max_dim:
        return img
    import cv2
    h, w = img.shape[:2]
    if max(h, w) <= max_dim:
        return img
    scale = max_dim / float(max(h, w))
    return cv2.resize(img, (int(w * scale), int(h * scale)),
                      interpolation=cv2.INTER_AREA)


def load_linear_rgb(path, half_size=False, max_dim=None):
    """
    Carga una imagen como RGB en LUZ LINEAL float32 [0,1].
    RAW  -> rawpy con gamma lineal, sin auto-bright, balance de cámara.
    LDR  -> se linealiza la gamma sRGB.
    half_size / max_dim sirven para medir rápido a baja resolución.
    """
    if is_raw(path):
        import rawpy
        with rawpy.imread(path) as raw:
            rgb16 = raw.postprocess(
                gamma=(1, 1),            # salida lineal
                no_auto_bright=True,     # no toques el brillo
                use_camera_wb=True,      # WB de la cámara
                output_bps=16,
                half_size=half_size,
            )
        lin = rgb16.astype(np.float32) / 65535.0
    else:
        srgb = _read_ldr_srgb(path)
        lin = srgb_to_linear(srgb)
    if max_dim:
        lin = _downscale(lin, max_dim)
    return lin


def save_frame(path, linear_rgb, bit_depth=8):
    """Guarda un fotograma: lineal -> sRGB -> 8/16 bits (PNG/TIFF según ext)."""
    import cv2
    srgb = linear_to_srgb(linear_rgb)
    if bit_depth == 16:
        arr = np.clip(srgb * 65535.0, 0, 65535).astype(np.uint16)
    else:
        arr = np.clip(srgb * 255.0, 0, 255).astype(np.uint8)
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    if not cv2.imwrite(path, bgr):
        raise IOError(f"No se pudo escribir: {path}")


def list_frames(folder):
    """Lista ordenada de fotogramas (RAW + LDR) de una carpeta."""
    files = []
    for f in os.listdir(folder):
        ext = os.path.splitext(f)[1].lower()
        if ext in RAW_EXTS or ext in LDR_EXTS:
            files.append(os.path.join(folder, f))
    files.sort()
    return files


# ----------------------------------------------------------------------------
#  INTERFAZ GRÁFICA (PySide6)
# ----------------------------------------------------------------------------

def run_gui():
    from PySide6 import QtCore, QtGui, QtWidgets
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
    from matplotlib.figure import Figure

    # ---- Hilos de trabajo ------------------------------------------------
    class MeasureWorker(QtCore.QThread):
        progress = QtCore.Signal(int, int)
        done = QtCore.Signal(object)
        error = QtCore.Signal(str)

        def __init__(self, files, exclude_top_pct, measure_dim):
            super().__init__()
            self.files = files
            self.exclude_top_pct = exclude_top_pct
            self.measure_dim = measure_dim

        def run(self):
            try:
                vals = []
                n = len(self.files)
                for i, f in enumerate(self.files):
                    lin = load_linear_rgb(f, half_size=is_raw(f),
                                          max_dim=self.measure_dim)
                    vals.append(measure_brightness(
                        luminance(lin), exclude_top_pct=self.exclude_top_pct))
                    self.progress.emit(i + 1, n)
                self.done.emit(np.array(vals, dtype=np.float64))
            except Exception as e:
                self.error.emit(repr(e))

    class RenderWorker(QtCore.QThread):
        progress = QtCore.Signal(int, int)
        done = QtCore.Signal(str)
        error = QtCore.Signal(str)

        def __init__(self, files, gains, out_dir, bit_depth, knee):
            super().__init__()
            self.files = files
            self.gains = gains
            self.out_dir = out_dir
            self.bit_depth = bit_depth
            self.knee = knee

        def run(self):
            try:
                os.makedirs(self.out_dir, exist_ok=True)
                n = len(self.files)
                ext = ".png" if self.bit_depth == 8 else ".tif"
                for i, f in enumerate(self.files):
                    lin = load_linear_rgb(f)
                    corr = apply_gain(lin, self.gains[i], knee=self.knee)
                    out = os.path.join(self.out_dir, f"frame_{i:05d}{ext}")
                    save_frame(out, corr, bit_depth=self.bit_depth)
                    self.progress.emit(i + 1, n)
                self.done.emit(self.out_dir)
            except Exception as e:
                self.error.emit(repr(e))

    # ---- Ventana principal ----------------------------------------------
    class MainWindow(QtWidgets.QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Deflicker Time-lapse  ·  RAW + JPEG")
            self.resize(1180, 760)

            self.files = []
            self.measured = None        # brillo lineal por fotograma
            self.target = None          # objetivo en stops
            self.gains = None
            self._preview_cache = {}

            self._build_ui()

        # -- construcción de la UI ----------------------------------------
        def _build_ui(self):
            central = QtWidgets.QWidget()
            self.setCentralWidget(central)
            root = QtWidgets.QHBoxLayout(central)

            # Panel izquierdo (controles)
            left = QtWidgets.QVBoxLayout()
            root.addLayout(left, 0)

            # 1) Entrada
            box_in = QtWidgets.QGroupBox("1 · Entrada")
            li = QtWidgets.QVBoxLayout(box_in)
            self.btn_folder = QtWidgets.QPushButton("Abrir carpeta de fotogramas…")
            self.btn_folder.clicked.connect(self.choose_folder)
            self.lbl_count = QtWidgets.QLabel("0 fotogramas")
            li.addWidget(self.btn_folder)
            li.addWidget(self.lbl_count)
            left.addWidget(box_in)

            # 2) Medición
            box_m = QtWidgets.QGroupBox("2 · Medir luminosidad")
            lm = QtWidgets.QFormLayout(box_m)
            self.sp_exclude = QtWidgets.QDoubleSpinBox()
            self.sp_exclude.setRange(0, 20); self.sp_exclude.setValue(1.0)
            self.sp_exclude.setSuffix(" %")
            self.sp_measdim = QtWidgets.QSpinBox()
            self.sp_measdim.setRange(200, 4000); self.sp_measdim.setValue(800)
            self.sp_measdim.setSuffix(" px")
            self.btn_measure = QtWidgets.QPushButton("Medir")
            self.btn_measure.clicked.connect(self.do_measure)
            lm.addRow("Excluir luces más brillantes:", self.sp_exclude)
            lm.addRow("Resolución de medida:", self.sp_measdim)
            lm.addRow(self.btn_measure)
            left.addWidget(box_m)

            # 3) Curva objetivo
            box_c = QtWidgets.QGroupBox("3 · Curva objetivo")
            lc = QtWidgets.QFormLayout(box_c)
            self.cmb_mode = QtWidgets.QComboBox()
            self.cmb_mode.addItems(["Deflicker (mantener arco)",
                                    "Rampa (inicio → fin)"])
            self.cmb_mode.currentIndexChanged.connect(self._mode_changed)
            self.sld_smooth = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            self.sld_smooth.setRange(1, 151); self.sld_smooth.setValue(21)
            self.sld_smooth.valueChanged.connect(self.recompute_target)
            self.lbl_smooth = QtWidgets.QLabel("21 fr")
            hb = QtWidgets.QHBoxLayout()
            hb.addWidget(self.sld_smooth); hb.addWidget(self.lbl_smooth)
            wsm = QtWidgets.QWidget(); wsm.setLayout(hb)

            self.sp_start = QtWidgets.QDoubleSpinBox()
            self.sp_start.setRange(0.01, 100); self.sp_start.setValue(40.0)
            self.sp_start.setSuffix(" %")
            self.sp_start.valueChanged.connect(self.recompute_target)
            self.sp_end = QtWidgets.QDoubleSpinBox()
            self.sp_end.setRange(0.01, 100); self.sp_end.setValue(3.0)
            self.sp_end.setSuffix(" %")
            self.sp_end.valueChanged.connect(self.recompute_target)
            self.btn_reset_ends = QtWidgets.QPushButton("Usar extremos medidos")
            self.btn_reset_ends.clicked.connect(self.reset_endpoints)

            lc.addRow("Modo:", self.cmb_mode)
            lc.addRow("Suavizado:", wsm)
            lc.addRow("Brillo inicial:", self.sp_start)
            lc.addRow("Brillo final:", self.sp_end)
            lc.addRow(self.btn_reset_ends)
            left.addWidget(box_c)

            # 4) Salida
            box_o = QtWidgets.QGroupBox("4 · Salida")
            lo = QtWidgets.QFormLayout(box_o)
            self.cmb_bits = QtWidgets.QComboBox()
            self.cmb_bits.addItems(["8 bits (PNG, para vídeo)",
                                    "16 bits (TIFF, para etalonar)"])
            self.sp_knee = QtWidgets.QDoubleSpinBox()
            self.sp_knee.setRange(0.50, 1.00); self.sp_knee.setSingleStep(0.05)
            self.sp_knee.setValue(1.00)
            self.btn_render = QtWidgets.QPushButton("Generar set corregido")
            self.btn_render.clicked.connect(self.do_render)
            self.sp_fps = QtWidgets.QSpinBox()
            self.sp_fps.setRange(1, 120); self.sp_fps.setValue(30)
            self.btn_video = QtWidgets.QPushButton("Montar vídeo (ffmpeg)")
            self.btn_video.clicked.connect(self.do_video)
            lo.addRow("Profundidad:", self.cmb_bits)
            lo.addRow("Rolloff altas luces:", self.sp_knee)
            lo.addRow(self.btn_render)
            lo.addRow("FPS:", self.sp_fps)
            lo.addRow(self.btn_video)
            left.addWidget(box_o)

            left.addStretch(1)
            self.progress = QtWidgets.QProgressBar()
            left.addWidget(self.progress)

            # Panel derecho (gráfica + preview)
            right = QtWidgets.QVBoxLayout()
            root.addLayout(right, 1)

            self.fig = Figure(figsize=(6, 3.2), tight_layout=True)
            self.canvas = FigureCanvas(self.fig)
            self.ax = self.fig.add_subplot(111)
            right.addWidget(self.canvas, 2)

            # Preview
            prow = QtWidgets.QHBoxLayout()
            self.sld_preview = QtWidgets.QSlider(QtCore.Qt.Horizontal)
            self.sld_preview.valueChanged.connect(self.update_preview)
            self.chk_orig = QtWidgets.QCheckBox("Ver original")
            self.chk_orig.stateChanged.connect(self.update_preview)
            prow.addWidget(QtWidgets.QLabel("Fotograma:"))
            prow.addWidget(self.sld_preview, 1)
            prow.addWidget(self.chk_orig)
            right.addLayout(prow)

            self.preview = QtWidgets.QLabel("Previsualización")
            self.preview.setAlignment(QtCore.Qt.AlignCenter)
            self.preview.setMinimumHeight(260)
            self.preview.setStyleSheet("background:#111; color:#888;")
            right.addWidget(self.preview, 1)

            self._mode_changed()
            self._set_enabled(False)

        def _set_enabled(self, on):
            for w in (self.btn_measure,):
                w.setEnabled(bool(self.files))
            for w in (self.cmb_mode, self.sld_smooth, self.sp_start, self.sp_end,
                      self.btn_reset_ends, self.btn_render, self.sld_preview,
                      self.chk_orig):
                w.setEnabled(on)
            self.btn_video.setEnabled(False)

        def _mode_changed(self):
            ramp = self.cmb_mode.currentIndex() == 1
            self.sp_start.setVisible(ramp)
            self.sp_end.setVisible(ramp)
            self.btn_reset_ends.setVisible(ramp)
            self.sld_smooth.setVisible(not ramp)
            self.lbl_smooth.setVisible(not ramp)
            self.recompute_target()

        # -- acciones ------------------------------------------------------
        def choose_folder(self):
            d = QtWidgets.QFileDialog.getExistingDirectory(self, "Carpeta de fotogramas")
            if not d:
                return
            self.files = list_frames(d)
            self.input_dir = d
            self.measured = None
            self.gains = None
            self._preview_cache.clear()
            self.lbl_count.setText(f"{len(self.files)} fotogramas")
            self.sld_preview.setRange(0, max(0, len(self.files) - 1))
            self._set_enabled(False)
            self.btn_measure.setEnabled(bool(self.files))
            self._plot()

        def do_measure(self):
            if not self.files:
                return
            self.btn_measure.setEnabled(False)
            self.mw = MeasureWorker(self.files, self.sp_exclude.value(),
                                    self.sp_measdim.value())
            self.mw.progress.connect(lambda i, n: self._set_progress(i, n))
            self.mw.done.connect(self._measure_done)
            self.mw.error.connect(self._show_error)
            self.mw.start()

        def _measure_done(self, vals):
            self.measured = vals
            self.btn_measure.setEnabled(True)
            self.reset_endpoints()
            self._set_enabled(True)
            self.recompute_target()
            self.update_preview()

        def reset_endpoints(self):
            if self.measured is None:
                return
            sm = moving_average(self.measured, 21)
            self.sp_start.blockSignals(True); self.sp_end.blockSignals(True)
            self.sp_start.setValue(float(np.clip(sm[0] * 100, 0.01, 100)))
            self.sp_end.setValue(float(np.clip(sm[-1] * 100, 0.01, 100)))
            self.sp_start.blockSignals(False); self.sp_end.blockSignals(False)
            self.recompute_target()

        def recompute_target(self):
            self.lbl_smooth.setText(f"{self.sld_smooth.value()} fr")
            if self.measured is None:
                self._plot(); return
            if self.cmb_mode.currentIndex() == 0:
                self.target = build_target_stops(
                    self.measured, mode="deflicker",
                    smoothing=self.sld_smooth.value())
            else:
                s_start = np.log2(max(self.sp_start.value() / 100.0, EPS))
                s_end = np.log2(max(self.sp_end.value() / 100.0, EPS))
                self.target = build_target_stops(
                    self.measured, mode="ramp",
                    start_stop=s_start, end_stop=s_end)
            self.gains = gains_from_target(self.measured, self.target)
            self._plot()
            self.update_preview()

        def _plot(self):
            self.ax.clear()
            if self.measured is not None:
                x = np.arange(self.measured.size)
                self.ax.plot(x, measured_stops(self.measured), color="#c0392b",
                             lw=0.9, alpha=0.8, label="Medido (con saltos)")
                if self.target is not None:
                    self.ax.plot(x, self.target, color="#2980b9", lw=2.0,
                                 label="Objetivo")
                self.ax.set_xlabel("Fotograma")
                self.ax.set_ylabel("Brillo (stops, log2)")
                self.ax.legend(loc="best", fontsize=8)
                self.ax.grid(alpha=0.25)
            else:
                self.ax.text(0.5, 0.5, "Mide la luminosidad para ver la curva",
                             ha="center", va="center", transform=self.ax.transAxes,
                             color="#888")
            self.canvas.draw_idle()

        def update_preview(self):
            if not self.files or self.measured is None:
                return
            i = self.sld_preview.value()
            if i not in self._preview_cache:
                self._preview_cache[i] = load_linear_rgb(self.files[i], max_dim=900)
            lin = self._preview_cache[i]
            if self.chk_orig.isChecked() or self.gains is None:
                disp = linear_to_srgb(lin)
            else:
                disp = linear_to_srgb(apply_gain(lin, self.gains[i],
                                                 knee=self.sp_knee.value()))
            arr = np.ascontiguousarray((np.clip(disp, 0, 1) * 255).astype(np.uint8))
            h, w, _ = arr.shape
            qimg = QtGui.QImage(arr.data, w, h, 3 * w, QtGui.QImage.Format_RGB888)
            pix = QtGui.QPixmap.fromImage(qimg).scaled(
                self.preview.width(), self.preview.height(),
                QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
            self.preview.setPixmap(pix)

        def do_render(self):
            if self.gains is None:
                return
            out = QtWidgets.QFileDialog.getExistingDirectory(self, "Carpeta de salida")
            if not out:
                return
            self.out_dir = out
            bits = 8 if self.cmb_bits.currentIndex() == 0 else 16
            self.btn_render.setEnabled(False)
            self.rw = RenderWorker(self.files, self.gains, out, bits,
                                   self.sp_knee.value())
            self.rw.progress.connect(self._set_progress)
            self.rw.done.connect(self._render_done)
            self.rw.error.connect(self._show_error)
            self.rw.start()

        def _render_done(self, out_dir):
            self.btn_render.setEnabled(True)
            self.btn_video.setEnabled(True)
            QtWidgets.QMessageBox.information(
                self, "Listo", f"Set corregido en:\n{out_dir}")

        def do_video(self):
            import shutil
            import glob as _glob
            ext = "png" if self.cmb_bits.currentIndex() == 0 else "tif"
            pattern = os.path.join(self.out_dir, f"frame_%05d.{ext}")
            out_mp4 = os.path.join(self.out_dir, "timelapse.mp4")

            # Busca ffmpeg: primero en el PATH, luego en rutas típicas de
            # winget / Chocolatey / instalación manual (por si el proceso de
            # Python heredó un PATH antiguo y no lo ve).
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg is None:
                cand = _glob.glob(os.path.expandvars(
                    r"%LOCALAPPDATA%\Microsoft\WinGet\Packages"
                    r"\Gyan.FFmpeg*\**\ffmpeg.exe"), recursive=True)
                cand += [r"C:\ffmpeg\bin\ffmpeg.exe",
                         r"C:\ProgramData\chocolatey\bin\ffmpeg.exe"]
                ffmpeg = next((c for c in cand if os.path.exists(c)), None)

            cmd = [ffmpeg or "ffmpeg", "-y", "-framerate", str(self.sp_fps.value()),
                   "-i", pattern, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                   "-crf", "18", out_mp4]

            if ffmpeg:
                try:
                    subprocess.run(cmd, check=True)
                    QtWidgets.QMessageBox.information(
                        self, "Vídeo", f"Generado:\n{out_mp4}")
                except subprocess.CalledProcessError as e:
                    QtWidgets.QMessageBox.critical(self, "Error ffmpeg", str(e))
                return

            # No se encontró ffmpeg: deja un .bat listo (doble clic) y copia
            # el comando al portapapeles para no tener que escribirlo a mano.
            bat = os.path.join(self.out_dir, "montar_video.bat")
            quoted = " ".join(f'"{c}"' if " " in c else c for c in cmd)
            with open(bat, "w", encoding="utf-8") as fh:
                fh.write("@echo off\r\n")
                fh.write('cd /d "%~dp0"\r\n')
                fh.write(quoted + "\r\n")
                fh.write("pause\r\n")
            QtWidgets.QApplication.clipboard().setText(" ".join(cmd))
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("ffmpeg no encontrado")
            box.setText(
                "No se encontró ffmpeg en este proceso.\n\n"
                "He dejado 'montar_video.bat' en la carpeta de salida: "
                "haz doble clic para crear el vídeo.\n\n"
                "El comando también está copiado en el portapapeles.")
            box.setDetailedText(" ".join(cmd))
            box.exec()

        def _set_progress(self, i, n):
            self.progress.setMaximum(n); self.progress.setValue(i)

        def _show_error(self, msg):
            self.btn_measure.setEnabled(True)
            self.btn_render.setEnabled(True)
            QtWidgets.QMessageBox.critical(self, "Error", msg)

    app = QtWidgets.QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    run_gui()
