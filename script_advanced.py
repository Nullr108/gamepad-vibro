import ctypes
from collections import deque
import json
import math
import time
import tkinter as tk
from tkinter import filedialog
from tkinter import messagebox
from tkinter import ttk

"""
Продвинутая "всасывающая" вибрация (suction / inward pull effect).

Идея (кратко):
- Асимметричный импульс (длинный pull + короткий release) создаёт ощущение "тяги".
- Сдвиг фазы между моторами создаёт иллюзию движения/потока.
- На pull-фазе моторы синхронны (усиливаем "тягу"), на release — асимметрия (мозг меньше "слышит" отдачу).
- Микровибрация на pull добавляет "текстуру потока".

Ограничения:
- без сторонних библиотек
- обновление ~20мс
- диапазон 0..65535
"""


# загружаем XInput (пробуем разные версии)
xinput = None
for dll in ["xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"]:
    try:
        xinput = ctypes.windll.LoadLibrary(dll)
        break
    except OSError:
        continue

if not xinput:
    raise Exception("XInput не найден")

user32 = ctypes.windll.user32
VK_LBUTTON = 0x01  # левая кнопка мыши


class XINPUT_VIBRATION(ctypes.Structure):
    _fields_ = [
        ("wLeftMotorSpeed", ctypes.c_ushort),
        ("wRightMotorSpeed", ctypes.c_ushort),
    ]


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def set_vibration(left, right):
    vibration = XINPUT_VIBRATION(int(left), int(right))
    xinput.XInputSetState(0, ctypes.byref(vibration))


def beat_envelope(phase, start, length, peak):
    """Базовый (симметричный) heartbeat, оставлен для совместимости."""
    if length <= 0:
        return 0
    if start <= phase < start + length:
        x = (phase - start) / length
        return int(peak * math.sin(math.pi * x))
    return 0


def suction_envelope(phase, start, length, peak, asymmetry):
    """
    Асимметричный импульс:
    - pull: длинный плавный рост (ease-in)
    - release: короткий резкий спад (чтобы отдача ощущалась минимально)

    Возвращает (amp, is_pulling).
    """
    if length <= 0:
        return 0, False
    if not (start <= phase < start + length):
        return 0, False

    x = (phase - start) / length  # 0..1
    a = clamp(float(asymmetry), 0.5, 0.9)  # доля времени на pull

    # Pull (втягивание): длинная часть импульса, нелинейный рост.
    if x < a:
        u = x / max(1e-6, a)  # 0..1
        # Чем больше a, тем длиннее "втягивание". Куб подчёркивает "подтягивание" в конце фазы.
        amp = int(float(peak) * (u**3))
        return amp, True

    # Release (возврат): короткая часть, быстрый спад (экспоненциально-подобный).
    v = (x - a) / max(1e-6, (1.0 - a))  # 0..1
    amp = int(float(peak) * ((1.0 - v) ** 4))
    return amp, False


def wrap_phase_sec(phase_sec, period_sec):
    """Оборачивает phase в диапазон [0, period)."""
    if period_sec <= 0:
        return 0.0
    return phase_sec % period_sec


class VibroApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Gamepad Vibro Control (Advanced Suction)")
        self.root.geometry("640x860")
        self.root.resizable(True, True)

        # boost/tempo state
        self.boost_start = None
        self.running = True
        self.tempo_boost = 0.0
        self.was_left_pressed = False
        self.last_tick_time = time.monotonic()
        self.heartbeat_phase = 0.0
        self.sidechain_env = 0.0
        self.left_history = deque(maxlen=220)
        self.right_history = deque(maxlen=220)
        self.scope_user_positioned = False
        self.scope_drag_offset = (0, 0)

        self.vars = {}
        self._build_ui()
        self._build_scope_overlay()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        # Вибрация стартует сразу после запуска окна.
        self.tick()

    def _add_slider(self, parent, text, key, minimum, maximum, value, resolution=1.0):
        frame = ttk.Frame(parent)
        frame.pack(fill="x", padx=10, pady=4)

        ttk.Label(frame, text=text).pack(anchor="w")
        self.vars[key] = tk.DoubleVar(value=value)

        scale = ttk.Scale(
            frame,
            from_=minimum,
            to=maximum,
            orient="horizontal",
            variable=self.vars[key],
        )
        scale.pack(fill="x")

        value_label = ttk.Label(frame, text=f"{value:.3f}")
        value_label.pack(anchor="e")

        def update_label(*_):
            current = self.vars[key].get()
            if resolution >= 1:
                value_label.config(text=f"{int(current)}")
            else:
                value_label.config(text=f"{current:.3f}")

        self.vars[key].trace_add("write", update_label)
        update_label()

    def _add_check(self, parent, text, key, value=True):
        frame = ttk.Frame(parent)
        frame.pack(fill="x", padx=10, pady=4)
        self.vars[key] = tk.BooleanVar(value=value)
        ttk.Checkbutton(frame, text=text, variable=self.vars[key]).pack(anchor="w")

    def _build_ui(self):
        # scrollable
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True, padx=10, pady=10)

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        container = ttk.Frame(canvas)

        container.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas_window = canvas.create_window((0, 0), window=container, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        def on_canvas_configure(event):
            canvas.itemconfigure(canvas_window, width=event.width)

        canvas.bind("<Configure>", on_canvas_configure)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def on_mousewheel(event):
            canvas.yview_scroll(int(-event.delta / 120), "units")

        canvas.bind_all("<MouseWheel>", on_mousewheel)

        ttk.Label(
            container,
            text="Сердечный ритм + ЛКМ + продвинутый Suction (2 мотора)",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        preset_row = ttk.Frame(container)
        preset_row.pack(fill="x", padx=10, pady=(0, 8))
        ttk.Button(preset_row, text="Сохранить пресет", command=self.save_preset).pack(side="left")
        ttk.Button(preset_row, text="Загрузить пресет", command=self.load_preset).pack(side="left", padx=(8, 0))

        # heartbeat
        self._add_slider(container, "Период цикла (сек)", "cycle_period", 0.4, 2.0, 1.0, 0.01)
        self._add_slider(container, "Начало 1-го удара", "beat1_start", 0.0, 1.0, 0.00, 0.01)
        self._add_slider(container, "Длительность 1-го удара", "beat1_len", 0.02, 0.30, 0.09, 0.005)
        self._add_slider(container, "Сила 1-го удара", "beat1_amp", 0, 65535, 65535)
        self._add_slider(container, "Начало 2-го удара", "beat2_start", 0.0, 1.0, 0.18, 0.01)
        self._add_slider(container, "Длительность 2-го удара", "beat2_len", 0.02, 0.30, 0.07, 0.005)
        self._add_slider(container, "Сила 2-го удара", "beat2_amp", 0, 65535, 65535)
        self._add_slider(container, "Фоновая вибрация", "base_amp", 0, 40000, 12000)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Suction / inward pull (включается поверх heartbeat)").pack(anchor="w")
        self._add_check(container, "Suction включён", "suction_enabled", True)
        self._add_slider(container, "Асимметрия (0.5..0.9)", "asymmetry", 0.5, 0.9, 0.82, 0.01)
        self._add_slider(container, "Сдвиг фаз моторов (сек)", "phase_shift_sec", 0.005, 0.05, 0.020, 0.001)
        self._add_slider(container, "Bias strength (0..0.5)", "bias_strength", 0.0, 0.5, 0.18, 0.01)
        self._add_slider(container, "Flow freq (Гц)", "flow_freq", 0.5, 10.0, 2.0, 0.1)
        self._add_slider(container, "Micro freq (Гц)", "high_freq", 50.0, 200.0, 90.0, 1.0)
        self._add_slider(container, "Micro amp", "micro_amp", 0, 3000, 900)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Ускорение (удерживать ЛКМ)").pack(anchor="w")
        self._add_slider(container, "Базовая сила ускорения", "boost_amp", 0, 65535, 62000)
        self._add_slider(container, "Потолок ускорения", "boost_max_cap", 0, 65535, 64500)
        self._add_slider(container, "Время разгона (сек)", "boost_ramp_sec", 0.05, 2.0, 0.45, 0.01)
        self._add_slider(container, "Крутизна гиперболы", "boost_k", 0.1, 30.0, 7.0, 0.1)
        self._add_slider(container, "Частота дрейфа (Гц)", "boost_drift_hz", 0.0, 30.0, 10.0, 0.1)
        self._add_slider(container, "Глубина дрейфа", "boost_drift_depth", 0, 10000, 3500)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Sidechain: пульс пригибает буст").pack(anchor="w")
        self._add_slider(container, "Сила sidechain", "sc_strength", 0.0, 1.0, 0.65, 0.01)
        self._add_slider(container, "Мин. доля буста", "sc_floor", 0.1, 1.0, 0.40, 0.01)
        self._add_slider(container, "Attack (сек)", "sc_attack", 0.005, 0.2, 0.02, 0.001)
        self._add_slider(container, "Release (сек)", "sc_release", 0.03, 0.6, 0.16, 0.005)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Механика темпа от нажатий ЛКМ").pack(anchor="w")
        self._add_slider(container, "Макс. ускорение ритма", "tempo_speedup_max", 0.0, 0.8, 0.45, 0.01)
        self._add_slider(container, "Прирост за нажатие", "tempo_press_gain", 0.01, 0.5, 0.12, 0.01)
        self._add_slider(container, "Скорость возврата к норме", "tempo_decay_per_sec", 0.05, 1.5, 0.35, 0.01)

        self.status_var = tk.StringVar(value="Current L/R: 0 / 0")
        ttk.Label(container, textvariable=self.status_var, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(8, 0)
        )

    def _serialize_preset(self):
        data = {
            "meta": {
                "app": "script_suction_advanced",
                "version": 1,
            },
            "values": {},
        }
        for key, var in self.vars.items():
            data["values"][key] = var.get()
        return data

    def _apply_preset_data(self, data):
        values = data.get("values", {})
        if not isinstance(values, dict):
            raise ValueError("Некорректный формат пресета: отсутствует values")

        for key, value in values.items():
            if key not in self.vars:
                continue
            var = self.vars[key]
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                try:
                    var.set(float(value))
                except (TypeError, ValueError):
                    continue

    def save_preset(self):
        path = filedialog.asksaveasfilename(
            title="Сохранить пресет",
            defaultextension=".json",
            filetypes=[("JSON preset", "*.json"), ("All files", "*.*")],
            initialfile="vibro_preset.json",
        )
        if not path:
            return
        try:
            data = self._serialize_preset()
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.status_var.set(f"Пресет сохранен: {path}")
        except OSError as exc:
            messagebox.showerror("Ошибка", f"Не удалось сохранить пресет:\n{exc}")

    def load_preset(self):
        path = filedialog.askopenfilename(
            title="Загрузить пресет",
            defaultextension=".json",
            filetypes=[("JSON preset", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._apply_preset_data(data)
            self.status_var.set(f"Пресет загружен: {path}")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            messagebox.showerror("Ошибка", f"Не удалось загрузить пресет:\n{exc}")

    def _build_scope_overlay(self):
        # Виджет поверх всего UI: не зависит от скролла, рисует осциллограмму моторов.
        self.scope_frame = tk.Frame(self.root, bg="#111111", bd=1, relief="solid")
        self.scope_title = tk.Label(
            self.scope_frame,
            text="Осциллограф L/R",
            bg="#111111",
            fg="#dddddd",
            font=("Segoe UI", 8, "bold"),
        )
        self.scope_title.pack(fill="x")
        self.scope_canvas = tk.Canvas(
            self.scope_frame,
            width=260,
            height=120,
            bg="#0a0a0a",
            highlightthickness=0,
        )
        self.scope_canvas.pack(fill="both", expand=True)

        # По умолчанию крепим в левый нижний угол окна.
        self._pin_scope_bottom_left()
        self.root.bind("<Configure>", self._on_root_configure)

        # Перетаскивание ЛКМ за заголовок или сам график.
        self.scope_title.bind("<Button-1>", self._start_scope_drag)
        self.scope_canvas.bind("<Button-1>", self._start_scope_drag)
        self.scope_title.bind("<B1-Motion>", self._drag_scope)
        self.scope_canvas.bind("<B1-Motion>", self._drag_scope)

    def _pin_scope_bottom_left(self):
        self.root.update_idletasks()
        h = max(1, self.root.winfo_height())
        self.scope_frame.place(x=12, y=h - 12, anchor="sw")

    def _on_root_configure(self, _event):
        if not self.scope_user_positioned:
            self._pin_scope_bottom_left()

    def _start_scope_drag(self, event):
        self.scope_user_positioned = True
        root_x = self.scope_frame.winfo_x()
        root_y = self.scope_frame.winfo_y()
        self.scope_drag_offset = (event.x_root - root_x, event.y_root - root_y)

    def _drag_scope(self, event):
        offset_x, offset_y = self.scope_drag_offset
        x = event.x_root - offset_x
        y = event.y_root - offset_y
        max_x = max(0, self.root.winfo_width() - self.scope_frame.winfo_width())
        max_y = max(0, self.root.winfo_height() - self.scope_frame.winfo_height())
        x = int(clamp(x, 0, max_x))
        y = int(clamp(y, 0, max_y))
        self.scope_frame.place(x=x, y=y, anchor="nw")

    def _draw_scope(self):
        c = self.scope_canvas
        c.delete("all")
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        mid = h / 2

        # Сетка
        c.create_line(0, mid, w, mid, fill="#2b2b2b")
        c.create_line(0, h - 1, w, h - 1, fill="#1d1d1d")
        c.create_line(0, 0, w, 0, fill="#1d1d1d")

        def make_points(values):
            if len(values) < 2:
                return []
            step = w / max(1, (len(values) - 1))
            pts = []
            for i, v in enumerate(values):
                x = i * step
                # 0..65535 -> h-2 .. 2
                y = (h - 2) - (clamp(v, 0, 65535) / 65535.0) * (h - 4)
                pts.extend((x, y))
            return pts

        left_points = make_points(self.left_history)
        right_points = make_points(self.right_history)
        if left_points:
            c.create_line(left_points, fill="#59a6ff", width=2, smooth=True)
        if right_points:
            c.create_line(right_points, fill="#ff7070", width=2, smooth=True)

        c.create_text(8, 8, text="L", anchor="nw", fill="#59a6ff", font=("Segoe UI", 8, "bold"))
        c.create_text(22, 8, text="R", anchor="nw", fill="#ff7070", font=("Segoe UI", 8, "bold"))

    def tick(self):
        if not self.running:
            return

        now = time.monotonic()
        dt = clamp(now - self.last_tick_time, 0.001, 0.2)
        self.last_tick_time = now

        # tempo mechanics (не ломаем текущую логику)
        normal_cycle_period = max(0.01, float(self.vars["cycle_period"].get()))
        is_left_pressed = (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0

        if is_left_pressed and not self.was_left_pressed:
            press_gain = float(self.vars["tempo_press_gain"].get())
            self.tempo_boost = min(1.0, self.tempo_boost + press_gain)
        self.was_left_pressed = is_left_pressed

        if not is_left_pressed:
            decay = float(self.vars["tempo_decay_per_sec"].get())
            self.tempo_boost = max(0.0, self.tempo_boost - decay * dt)

        tempo_speedup_max = float(self.vars["tempo_speedup_max"].get())
        effective_cycle_period = normal_cycle_period * (1.0 - tempo_speedup_max * self.tempo_boost)
        effective_cycle_period = max(0.12, float(effective_cycle_period))

        # сердце идёт "по фазе", чтобы не зависеть от абсолютного now%period
        self.heartbeat_phase = (self.heartbeat_phase + dt / effective_cycle_period) % 1.0
        phase_l = self.heartbeat_phase * effective_cycle_period  # секунды внутри цикла

        base_amp = float(self.vars["base_amp"].get())
        beat1_start = float(self.vars["beat1_start"].get()) * effective_cycle_period
        beat1_len = float(self.vars["beat1_len"].get())
        beat1_amp = float(self.vars["beat1_amp"].get())
        beat2_start = float(self.vars["beat2_start"].get()) * effective_cycle_period
        beat2_len = float(self.vars["beat2_len"].get())
        beat2_amp = float(self.vars["beat2_amp"].get())

        # suction params
        suction_enabled = bool(self.vars["suction_enabled"].get())
        asymmetry = float(self.vars["asymmetry"].get())
        phase_shift_sec = float(self.vars["phase_shift_sec"].get())
        bias_strength = float(self.vars["bias_strength"].get())
        flow_freq = float(self.vars["flow_freq"].get())
        high_freq = float(self.vars["high_freq"].get())
        micro_amp = float(self.vars["micro_amp"].get())

        # right motor phase: small delay to create motion illusion
        phase_r = wrap_phase_sec(phase_l - phase_shift_sec, effective_cycle_period)

        def env_for_phase(phase_sec, start, length, peak):
            if not suction_enabled:
                return beat_envelope(phase_sec, start, length, peak), False
            return suction_envelope(phase_sec, start, length, peak, asymmetry)

        def max_beat_env(phase_sec):
            # выбираем самый сильный удар и переносим его pulling-флаг
            a1, p1 = env_for_phase(phase_sec, beat1_start, beat1_len, beat1_amp)
            a2, p2 = env_for_phase(phase_sec, beat2_start, beat2_len, beat2_amp)
            if a1 >= a2:
                return a1, p1
            return a2, p2

        left_pulse, left_pulling = max_beat_env(phase_l)
        right_pulse, _right_pulling = max_beat_env(phase_r)

        # Важная часть иллюзии:
        # - pull: делаем моторы синхронными (тяга ощущается "внутрь")
        # - release: нарушаем симметрию, чтобы отдача была слабее
        pulling_phase = bool(left_pulling)
        if suction_enabled and pulling_phase:
            # синхронизация на pull (усиливаем эффект "тяги")
            right_pulse = left_pulse
        elif suction_enabled and (not pulling_phase):
            # подавление отдачи на release
            right_pulse = int(right_pulse * 0.5)

        # микровибрация только на pull (текстура потока)
        micro = 0.0
        if suction_enabled and pulling_phase and micro_amp > 0 and high_freq > 0:
            micro = math.sin(2 * math.pi * high_freq * now) * micro_amp

        # flow bias (градиент амплитуды между моторами)
        bias = 0.0
        if suction_enabled and bias_strength > 0 and flow_freq > 0:
            bias = math.sin(2 * math.pi * flow_freq * now) * clamp(bias_strength, 0.0, 0.5)

        # собираем heartbeat-layer отдельно по моторам
        left_heartbeat = base_amp + float(left_pulse) + micro
        right_heartbeat = base_amp + float(right_pulse) + micro

        # применяем bias как направленную разницу
        left_heartbeat *= (1.0 - bias)
        right_heartbeat *= (1.0 + bias)

        left_heartbeat = clamp(left_heartbeat, 0.0, 65535.0)
        right_heartbeat = clamp(right_heartbeat, 0.0, 65535.0)

        # boost-layer (сохраняем логику: гиперболический разгон + синус-дрейф)
        boost_layer = 0.0
        if is_left_pressed:
            if self.boost_start is None:
                self.boost_start = now

            boost_amp = float(self.vars["boost_amp"].get())
            boost_max_cap = float(self.vars["boost_max_cap"].get())
            boost_ramp_sec = max(0.01, float(self.vars["boost_ramp_sec"].get()))
            boost_k = max(0.01, float(self.vars["boost_k"].get()))
            boost_drift_hz = float(self.vars["boost_drift_hz"].get())
            boost_drift_depth = float(self.vars["boost_drift_depth"].get())

            t = min(1.0, (now - self.boost_start) / boost_ramp_sec)
            curve = (boost_k * t * t) / (1.0 + boost_k * t * t)
            curve_max = boost_k / (1.0 + boost_k)
            curve = curve / max(0.0001, curve_max)

            drift = math.sin(2 * math.pi * boost_drift_hz * now)
            boost_dynamic = boost_amp + boost_drift_depth * drift
            boost_dynamic = clamp(boost_dynamic, base_amp, boost_max_cap)
            boost_layer = base_amp + (boost_dynamic - base_amp) * curve
        else:
            self.boost_start = None

        # Sidechain: при пике heartbeat буст кратковременно "пригибается",
        # чтобы удары пульса оставались читаемыми на любом уровне boost.
        peak_ref = max(1.0, beat1_amp, beat2_amp)
        pulse_drive = clamp(max(left_pulse, right_pulse) / peak_ref, 0.0, 1.0)

        sc_attack = max(0.001, float(self.vars["sc_attack"].get()))
        sc_release = max(0.001, float(self.vars["sc_release"].get()))
        if pulse_drive > self.sidechain_env:
            coeff = min(1.0, dt / sc_attack)
        else:
            coeff = min(1.0, dt / sc_release)
        self.sidechain_env += (pulse_drive - self.sidechain_env) * coeff

        sc_strength = clamp(float(self.vars["sc_strength"].get()), 0.0, 1.0)
        sc_floor = clamp(float(self.vars["sc_floor"].get()), 0.1, 1.0)
        duck = 1.0 - sc_strength * self.sidechain_env
        boost_ratio = max(sc_floor, duck)
        boost_sc = base_amp + (boost_layer - base_amp) * boost_ratio

        # финальное наложение: heartbeat остаётся впереди, boost чувствуется между ударами
        left = max(left_heartbeat, boost_sc)
        right = max(right_heartbeat, boost_sc)

        left = int(clamp(left, 0.0, 65535.0))
        right = int(clamp(right, 0.0, 65535.0))

        set_vibration(left, right)
        self.left_history.append(left)
        self.right_history.append(right)
        self._draw_scope()
        self.status_var.set(
            f"L/R: {left} / {right} | Tempo: {self.tempo_boost:.2f} | SC: {self.sidechain_env:.2f} | Cycle: {effective_cycle_period:.3f}s"
        )

        self.root.after(20, self.tick)

    def on_close(self):
        self.running = False
        self.root.unbind("<Configure>")
        self.root.unbind_all("<MouseWheel>")
        set_vibration(0, 0)
        self.root.destroy()


if __name__ == "__main__":
    app_root = tk.Tk()
    style = ttk.Style(app_root)
    if "vista" in style.theme_names():
        style.theme_use("vista")
    VibroApp(app_root)
    app_root.mainloop()

