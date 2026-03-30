import ctypes
import math
import time
import tkinter as tk
from tkinter import ttk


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


def set_vibration(left, right):
    vibration = XINPUT_VIBRATION(int(left), int(right))
    xinput.XInputSetState(0, ctypes.byref(vibration))


def beat_envelope(phase, start, length, peak):
    if length <= 0:
        return 0
    if start <= phase < start + length:
        x = (phase - start) / length
        return int(peak * math.sin(math.pi * x))
    return 0


class VibroApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Gamepad Vibro Control")
        self.root.geometry("620x760")
        self.root.resizable(True, True)

        self.boost_start = None
        self.running = True
        self.tempo_boost = 0.0
        self.was_backward_pressed = False
        self.last_tick_time = time.monotonic()
        self.heartbeat_phase = 0.0

        self.vars = {}
        self._build_ui()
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

    def _build_ui(self):
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True, padx=10, pady=10)

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        container = ttk.Frame(canvas)

        container.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas_window = canvas.create_window((0, 0), window=container, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        def on_canvas_configure(event):
            canvas.itemconfigure(canvas_window, width=event.width)

        canvas.bind("<Configure>", on_canvas_configure)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def on_mousewheel(event):
            canvas.yview_scroll(int(-event.delta / 120), "units")

        # Прокрутка колесом мыши.
        canvas.bind_all("<MouseWheel>", on_mousewheel)

        ttk.Label(
            container,
            text="Сердечный ритм + ускорение (ЛКМ)",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self._add_slider(container, "Период цикла (сек)", "cycle_period", 0.4, 2.0, 1.0, 0.01)
        self._add_slider(container, "Начало 1-го удара", "beat1_start", 0.0, 1.0, 0.00, 0.01)
        self._add_slider(container, "Длительность 1-го удара", "beat1_len", 0.02, 0.30, 0.09, 0.005)
        self._add_slider(container, "Сила 1-го удара", "beat1_amp", 0, 65535, 65535)
        self._add_slider(container, "Начало 2-го удара", "beat2_start", 0.0, 1.0, 0.18, 0.01)
        self._add_slider(container, "Длительность 2-го удара", "beat2_len", 0.02, 0.30, 0.07, 0.005)
        self._add_slider(container, "Сила 2-го удара", "beat2_amp", 0, 65535, 65535)
        self._add_slider(container, "Фоновая вибрация", "base_amp", 0, 40000, 12000)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Ускорение (удерживать ЛКМ)").pack(anchor="w")

        self._add_slider(container, "Базовая сила ускорения", "boost_amp", 0, 65535, 62000)
        self._add_slider(container, "Потолок ускорения", "boost_max_cap", 0, 65535, 64500)
        self._add_slider(container, "Время разгона (сек)", "boost_ramp_sec", 0.05, 2.0, 0.45, 0.01)
        self._add_slider(container, "Крутизна гиперболы", "boost_k", 0.1, 30.0, 7.0, 0.1)
        self._add_slider(container, "Частота дрейфа (Гц)", "boost_drift_hz", 0.0, 30.0, 10.0, 0.1)
        self._add_slider(container, "Глубина дрейфа", "boost_drift_depth", 0, 10000, 3500)

        ttk.Separator(container, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(container, text="Механика темпа от нажатий ЛКМ").pack(anchor="w")
        self._add_slider(container, "Макс. ускорение ритма", "tempo_speedup_max", 0.0, 0.8, 0.45, 0.01)
        self._add_slider(container, "Прирост за нажатие", "tempo_press_gain", 0.01, 0.5, 0.12, 0.01)
        self._add_slider(container, "Скорость возврата к норме", "tempo_decay_per_sec", 0.05, 1.5, 0.35, 0.01)

        self.status_var = tk.StringVar(value="Current amp: 0")
        ttk.Label(container, textvariable=self.status_var, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(8, 0)
        )

    def tick(self):
        if not self.running:
            return

        now = time.monotonic()
        dt = max(0.001, min(0.2, now - self.last_tick_time))
        self.last_tick_time = now

        normal_cycle_period = max(0.01, self.vars["cycle_period"].get())

        # Механика: каждое новое нажатие Backward ускоряет ритм;
        # если кнопку перестали нажимать, темп плавно возвращается к норме.
        is_left_pressed = (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0
        if is_left_pressed and not self.was_backward_pressed:
            press_gain = self.vars["tempo_press_gain"].get()
            self.tempo_boost = min(1.0, self.tempo_boost + press_gain)
        self.was_backward_pressed = is_left_pressed

        if not is_left_pressed:
            decay = self.vars["tempo_decay_per_sec"].get()
            self.tempo_boost = max(0.0, self.tempo_boost - decay * dt)

        tempo_speedup_max = self.vars["tempo_speedup_max"].get()
        effective_cycle_period = normal_cycle_period * (1.0 - tempo_speedup_max * self.tempo_boost)
        effective_cycle_period = max(0.12, effective_cycle_period)

        self.heartbeat_phase = (self.heartbeat_phase + dt / effective_cycle_period) % 1.0
        phase = self.heartbeat_phase * effective_cycle_period

        beat1_start = self.vars["beat1_start"].get() * effective_cycle_period
        beat1_len = self.vars["beat1_len"].get()
        beat1_amp = self.vars["beat1_amp"].get()

        beat2_start = self.vars["beat2_start"].get() * effective_cycle_period
        beat2_len = self.vars["beat2_len"].get()
        beat2_amp = self.vars["beat2_amp"].get()

        base_amp = self.vars["base_amp"].get()

        pulse_amp = max(
            beat_envelope(phase, beat1_start, beat1_len, beat1_amp),
            beat_envelope(phase, beat2_start, beat2_len, beat2_amp),
        )
        heartbeat_amp = min(65535, int(base_amp + pulse_amp))

        if is_left_pressed:
            if self.boost_start is None:
                self.boost_start = now

            boost_amp = self.vars["boost_amp"].get()
            boost_max_cap = self.vars["boost_max_cap"].get()
            boost_ramp_sec = max(0.01, self.vars["boost_ramp_sec"].get())
            boost_k = max(0.01, self.vars["boost_k"].get())
            boost_drift_hz = self.vars["boost_drift_hz"].get()
            boost_drift_depth = self.vars["boost_drift_depth"].get()

            t = min(1.0, (now - self.boost_start) / boost_ramp_sec)
            curve = (boost_k * t * t) / (1.0 + boost_k * t * t)
            curve_max = boost_k / (1.0 + boost_k)
            curve = curve / max(0.0001, curve_max)

            drift = math.sin(2 * math.pi * boost_drift_hz * now)
            boost_dynamic = int(boost_amp + boost_drift_depth * drift)
            boost_dynamic = max(int(base_amp), min(int(boost_max_cap), boost_dynamic))

            boost_layer = int(base_amp + (boost_dynamic - base_amp) * curve)
            amp = max(heartbeat_amp, boost_layer)
        else:
            self.boost_start = None
            amp = heartbeat_amp

        amp = max(0, min(65535, int(amp)))
        set_vibration(amp, amp)
        self.status_var.set(
            f"Current amp: {amp} | Tempo boost: {self.tempo_boost:.2f} | Cycle: {effective_cycle_period:.3f}s"
        )

        self.root.after(20, self.tick)

    def on_close(self):
        self.running = False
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