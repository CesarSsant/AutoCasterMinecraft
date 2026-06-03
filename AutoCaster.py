import tkinter as tk
from tkinter import messagebox
import threading
import time
import sys

try:
    from pynput import keyboard as pynput_keyboard
    from pynput.keyboard import Key, Controller
    PYNPUT_AVAILABLE = True
except ImportError:
    PYNPUT_AVAILABLE = False

try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_AVAILABLE = True
except ImportError:
    TRAY_AVAILABLE = False

# ─────────────────────────────────────────────
#  ESTADO GLOBAL
# ─────────────────────────────────────────────
rules            = []
is_running       = False
current_rule_idx = 0
loop_thread      = None
rule_gap         = 0.0

TOGGLE_KEY       = None
kb_controller    = Controller() if PYNPUT_AVAILABLE else None

# Callback para atualizar o log na UI (definido pela app)
_status_callback = None

def set_status_callback(fn):
    global _status_callback
    _status_callback = fn

def log_status(msg: str):
    if _status_callback:
        try:
            _status_callback(msg)
        except Exception:
            pass

SPECIAL_KEYS = {
    "space": Key.space, "enter": Key.enter, "tab": Key.tab,
    "backspace": Key.backspace, "esc": Key.esc, "delete": Key.delete,
    "up": Key.up, "down": Key.down, "left": Key.left, "right": Key.right,
    "f1": Key.f1, "f2": Key.f2, "f3": Key.f3, "f4": Key.f4,
    "f5": Key.f5, "f6": Key.f6, "f7": Key.f7, "f8": Key.f8,
    "f9": Key.f9, "f10": Key.f10, "f11": Key.f11, "f12": Key.f12,
    "shift": Key.shift, "ctrl": Key.ctrl, "alt": Key.alt,
} if PYNPUT_AVAILABLE else {}

# ─────────────────────────────────────────────
#  CORES E FONTES
# ─────────────────────────────────────────────
BG      = "#0d0f14"
SURFACE = "#161922"
CARD    = "#1e2230"
BORDER  = "#2a2f3e"
ACCENT  = "#00e5ff"
ACCENT2 = "#7c4dff"
RED     = "#ff3d5e"
GREEN   = "#00e676"
TEXT    = "#e8eaf0"
MUTED   = "#6b7280"
FONT    = ("Consolas", 11)
FONT_SM = ("Consolas", 9)
FONT_LG = ("Consolas", 14, "bold")

# ─────────────────────────────────────────────
#  ÍCONE SYSTEM TRAY (gerado em memória)
# ─────────────────────────────────────────────
def _make_tray_icon(active=False):
    """Cria um ícone 64x64 para o system tray."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # fundo arredondado
    d.ellipse([2, 2, size-3, size-3], fill=(30, 34, 48, 255))
    # raio/símbolo ⚡
    color = (0, 229, 255) if not active else (0, 230, 118)
    # triângulo "play" ou quadrado "stop" simples
    if active:
        # quadrado verde = ativo
        d.rectangle([20, 20, 44, 44], fill=color)
    else:
        # triângulo azul = inativo
        d.polygon([(20, 16), (20, 48), (48, 32)], fill=color)
    return img

# ─────────────────────────────────────────────
#  LÓGICA DO LOOP
# ─────────────────────────────────────────────

# cooldown_until[i] = timestamp (time.monotonic) em que a regra i estará disponível
cooldown_until: list[float] = []

def _interruptible_sleep(seconds):
    steps = int(seconds / 0.05)
    rem   = seconds - steps * 0.05
    for _ in range(steps):
        if not is_running:
            return
        time.sleep(0.05)
    if is_running and rem > 0:
        time.sleep(rem)

def press_key(key_str, duration, rule_num):
    if not PYNPUT_AVAILABLE:
        return
    k = SPECIAL_KEYS.get(key_str.lower())
    if k is None:
        try:
            k = pynput_keyboard.KeyCode.from_char(key_str[0])
        except Exception:
            return
    try:
        kb_controller.press(k)
        # mostra progresso do pressionamento em steps de ~0.1s
        elapsed = 0.0
        step = 0.05
        steps = int(duration / step)
        rem   = duration - steps * step
        for _ in range(steps):
            if not is_running:
                kb_controller.release(k)
                return
            time.sleep(step)
            elapsed += step
            log_status(f"Regra {rule_num}: [{key_str}] pressionada há {elapsed:.1f}s")
        if is_running and rem > 0:
            time.sleep(rem)
        kb_controller.release(k)
    except Exception:
        pass

def loop_worker():
    """
    Mecânica de cooldown individual:
    - Cada regra tem seu próprio timer de espera.
    - O loop percorre as regras em ordem, pulando as que ainda estão em cooldown.
    - Se TODAS estiverem em cooldown, espera até a que tiver menor tempo restante
      e continua a partir dela.
    - O intervalo entre regras (rule_gap) é aplicado após cada execução bem-sucedida.
    """
    global current_rule_idx, cooldown_until

    # inicializa cooldowns zerados para todas as regras atuais
    cooldown_until = [0.0] * len(rules)
    current_rule_idx = 0

    while is_running:
        if not rules:
            time.sleep(0.1)
            continue

        n = len(rules)

        # Ajusta o tamanho do array de cooldowns se regras foram adicionadas/removidas
        while len(cooldown_until) < n:
            cooldown_until.append(0.0)

        now = time.monotonic()

        # Tenta encontrar a próxima regra disponível a partir de current_rule_idx
        # Dá uma volta completa procurando a primeira sem cooldown
        found_idx = None
        skipped   = []
        for offset in range(n):
            idx = (current_rule_idx + offset) % n
            if time.monotonic() >= cooldown_until[idx]:
                found_idx = idx
                break
            else:
                rem = cooldown_until[idx] - time.monotonic()
                skipped.append((idx, rem))

        # Loga regras puladas por CD
        for (sidx, srem) in skipped:
            rn = sidx + 1
            log_status(f"Regra {rn} em CD ({srem:.1f}s restantes). Passando para próxima...")
            time.sleep(0.05)  # pequena pausa para a mensagem ser legível

        if found_idx is None:
            # Todas em cooldown — espera a de menor tempo restante
            now = time.monotonic()
            min_idx = min(range(n), key=lambda i: cooldown_until[i])
            wait_needed = cooldown_until[min_idx] - now
            min_rn = min_idx + 1
            if wait_needed > 0:
                # mostra countdown em tempo real
                deadline = time.monotonic() + wait_needed
                while is_running:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    log_status(f"Todas em CD. Aguardando regra {min_rn} ({left:.1f}s)...")
                    time.sleep(0.1)
            if not is_running:
                break
            current_rule_idx = min_idx
            continue

        current_rule_idx = found_idx
        rule = rules[current_rule_idx]
        rn   = current_rule_idx + 1

        try:
            key_str = rule["key"]
            press_d = float(rule["press_time"])
            wait_d  = float(rule["wait_time"])
        except (KeyError, ValueError):
            current_rule_idx = (current_rule_idx + 1) % n
            continue

        # Executa a tecla
        if is_running:
            log_status(f"Executando regra {rn}: [{key_str}]...")
            press_key(key_str, press_d, rn)

        # Registra cooldown desta regra (somente se wait_time > 0)
        if wait_d > 0:
            cooldown_until[current_rule_idx] = time.monotonic() + wait_d
            log_status(f"Regra {rn} concluída. CD de {wait_d:.1f}s iniciado.")
        else:
            log_status(f"Regra {rn} concluída. Sem cooldown.")

        # Avança para a próxima na sequência
        current_rule_idx = (current_rule_idx + 1) % n

        # Intervalo global entre execuções
        if is_running and rule_gap > 0:
            log_status(f"Intervalo entre regras: {rule_gap:.1f}s...")
            _interruptible_sleep(rule_gap)

def toggle_loop(app):
    global is_running, loop_thread
    if is_running:
        is_running = False
        app.update_status(False)
    else:
        if not rules:
            messagebox.showwarning("Sem regras", "Adicione pelo menos uma regra antes de ligar.")
            return
        is_running = True
        cooldown_until.clear()
        cooldown_until.extend([0.0] * len(rules))
        app.update_status(True)
        loop_thread = threading.Thread(target=loop_worker, daemon=True)
        loop_thread.start()

# ─────────────────────────────────────────────
#  LISTENER DE TECLA GLOBAL
# ─────────────────────────────────────────────
_global_listener = None

def start_global_listener(app):
    global _global_listener
    if not PYNPUT_AVAILABLE:
        return

    def on_press(key):
        if TOGGLE_KEY is None:
            return
        try:
            char = key.char if hasattr(key, 'char') else str(key).replace("Key.", "")
            if char and char.lower() == TOGGLE_KEY.lower():
                app.root.after(0, lambda: toggle_loop(app))
        except Exception:
            pass

    if _global_listener:
        try:
            _global_listener.stop()
        except Exception:
            pass

    _global_listener = pynput_keyboard.Listener(on_press=on_press)
    _global_listener.daemon = True
    _global_listener.start()

# ─────────────────────────────────────────────
#  DIÁLOGO: NOVA / EDITAR REGRA
# ─────────────────────────────────────────────
class RuleDialog(tk.Toplevel):
    def __init__(self, parent, rule=None, on_save=None):
        super().__init__(parent)
        self.on_save      = on_save
        self.captured_key = tk.StringVar(value=rule["key"]        if rule else "")
        self.press_time   = tk.StringVar(value=str(rule["press_time"]) if rule else "0.5")
        self.wait_time    = tk.StringVar(value=str(rule["wait_time"])  if rule else "5.0")
        self._mapping     = False

        self.title("Editar Regra" if rule else "Nova Regra")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self._build()
        self.update_idletasks()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        w, h = 400, 330
        self.geometry(f"{w}x{h}+{px+(pw-w)//2}+{py+(ph-h)//2}")

    def _build(self):
        pad = dict(padx=24, pady=9)

        tk.Label(self, text="CONFIGURAR REGRA", font=FONT_LG,
                 bg=BG, fg=ACCENT).pack(pady=(22, 6))
        tk.Frame(self, height=1, bg=BORDER).pack(fill="x", padx=20)

        # Tecla
        f1 = tk.Frame(self, bg=BG); f1.pack(fill="x", **pad)
        tk.Label(f1, text="Tecla mapeada", font=FONT, bg=BG, fg=MUTED,
                 width=18, anchor="w").pack(side="left")
        self.key_btn = tk.Button(
            f1, textvariable=self.captured_key,
            font=FONT, bg=CARD, fg=ACCENT,
            activebackground=BORDER, activeforeground=ACCENT,
            relief="flat", bd=0, cursor="hand2", width=10,
            command=self._start_mapping)
        self.key_btn.pack(side="left", padx=(6, 0))
        self.map_hint = tk.Label(f1, text="← clique", font=FONT_SM, bg=BG, fg=MUTED)
        self.map_hint.pack(side="left", padx=6)

        # Tempo pressionado
        f2 = tk.Frame(self, bg=BG); f2.pack(fill="x", **pad)
        tk.Label(f2, text="Tempo pressionado (s)", font=FONT, bg=BG, fg=MUTED,
                 width=22, anchor="w").pack(side="left")
        tk.Entry(f2, textvariable=self.press_time, font=FONT,
                 bg=CARD, fg=TEXT, insertbackground=ACCENT,
                 relief="flat", bd=0, width=8).pack(side="left")

        # Tempo de espera
        f3 = tk.Frame(self, bg=BG); f3.pack(fill="x", **pad)
        tk.Label(f3, text="Tempo de espera (s)", font=FONT, bg=BG, fg=MUTED,
                 width=22, anchor="w").pack(side="left")
        tk.Entry(f3, textvariable=self.wait_time, font=FONT,
                 bg=CARD, fg=TEXT, insertbackground=ACCENT,
                 relief="flat", bd=0, width=8).pack(side="left")

        tk.Frame(self, height=1, bg=BORDER).pack(fill="x", padx=20, pady=(12, 0))
        bf = tk.Frame(self, bg=BG); bf.pack(pady=14)
        tk.Button(bf, text="Cancelar", font=FONT, bg=CARD, fg=RED,
                  activebackground=BORDER, activeforeground=RED,
                  relief="flat", bd=0, padx=20, pady=7,
                  cursor="hand2", command=self.destroy).pack(side="left", padx=8)
        tk.Button(bf, text="  Salvar  ", font=FONT, bg=ACCENT2, fg=BG,
                  activebackground="#5e35b1", activeforeground=BG,
                  relief="flat", bd=0, padx=20, pady=7,
                  cursor="hand2", command=self._save).pack(side="left", padx=8)

    def _start_mapping(self):
        if not PYNPUT_AVAILABLE:
            messagebox.showerror("Erro", "pynput não instalado.")
            return
        self._mapping = True
        self.map_hint.config(text="pressione...", fg=ACCENT2)
        self.captured_key.set("...")

        def on_press(key):
            if not self._mapping:
                return False
            try:
                ch = key.char if hasattr(key, 'char') else str(key).replace("Key.", "")
            except Exception:
                ch = str(key).replace("Key.", "")
            self.captured_key.set(ch or "?")
            self._mapping = False
            self.map_hint.config(text="✓ capturada", fg=GREEN)
            return False

        t = pynput_keyboard.Listener(on_press=on_press)
        t.daemon = True
        t.start()

    def _save(self):
        key = self.captured_key.get().strip()
        if not key or key in ("", "..."):
            messagebox.showerror("Erro", "Mapeie uma tecla primeiro.")
            return
        try:
            pt = float(self.press_time.get())
            wt = float(self.wait_time.get())
            assert pt > 0 and wt >= 0
        except Exception:
            messagebox.showerror("Erro", "Tempos inválidos (números positivos).")
            return
        if self.on_save:
            self.on_save({"key": key, "press_time": pt, "wait_time": wt})
        self.destroy()

# ─────────────────────────────────────────────
#  DIÁLOGO: MAPEAR TECLA LIGA/DESLIGA
# ─────────────────────────────────────────────
class ToggleKeyDialog(tk.Toplevel):
    def __init__(self, parent, on_save):
        super().__init__(parent)
        self.on_save  = on_save
        self._captured = tk.StringVar(value="")
        self._mapping  = False
        self.title("Tecla Liga/Desliga")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.grab_set()
        self._build()
        self.update_idletasks()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        w, h = 340, 210
        self.geometry(f"{w}x{h}+{px+(pw-w)//2}+{py+(ph-h)//2}")

    def _build(self):
        tk.Label(self, text="TECLA DE ATIVAÇÃO", font=FONT_LG,
                 bg=BG, fg=ACCENT).pack(pady=(22, 6))
        tk.Frame(self, height=1, bg=BORDER).pack(fill="x", padx=20)
        tk.Label(self, text="Liga/desliga o loop em segundo plano",
                 font=FONT_SM, bg=BG, fg=MUTED).pack(pady=8)

        row = tk.Frame(self, bg=BG); row.pack()
        self.key_btn = tk.Button(
            row, textvariable=self._captured,
            font=FONT_LG, bg=CARD, fg=ACCENT2,
            activebackground=BORDER, activeforeground=ACCENT2,
            relief="flat", bd=0, cursor="hand2", width=8,
            command=self._start)
        self.key_btn.pack(side="left", padx=4)
        self.hint = tk.Label(row, text="← clique para mapear",
                              font=FONT_SM, bg=BG, fg=MUTED)
        self.hint.pack(side="left")

        tk.Frame(self, height=1, bg=BORDER).pack(fill="x", padx=20, pady=10)
        bf = tk.Frame(self, bg=BG); bf.pack()
        tk.Button(bf, text="Cancelar", font=FONT, bg=CARD, fg=RED,
                  activebackground=BORDER, activeforeground=RED,
                  relief="flat", bd=0, padx=16, pady=6,
                  cursor="hand2", command=self.destroy).pack(side="left", padx=6)
        tk.Button(bf, text="Confirmar", font=FONT, bg=CARD, fg=GREEN,
                  activebackground=BORDER, activeforeground=GREEN,
                  relief="flat", bd=0, padx=16, pady=6,
                  cursor="hand2", command=self._save).pack(side="left", padx=6)

    def _start(self):
        if not PYNPUT_AVAILABLE:
            return
        self._mapping = True
        self._captured.set("...")
        self.hint.config(text="pressione a tecla...", fg=ACCENT2)

        def on_press(key):
            if not self._mapping:
                return False
            try:
                ch = key.char if hasattr(key, 'char') else str(key).replace("Key.", "")
            except Exception:
                ch = str(key).replace("Key.", "")
            self._captured.set(ch or "?")
            self._mapping = False
            self.hint.config(text="✓ capturada", fg=GREEN)
            return False

        t = pynput_keyboard.Listener(on_press=on_press)
        t.daemon = True
        t.start()

    def _save(self):
        k = self._captured.get().strip()
        if not k or k in ("", "..."):
            messagebox.showerror("Erro", "Mapeie uma tecla.")
            return
        self.on_save(k)
        self.destroy()

# ─────────────────────────────────────────────
#  JANELA PRINCIPAL
# ─────────────────────────────────────────────
class AutoCasterApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("AutoCaster")
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.geometry("520x680")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.overrideredirect(True)

        self._drag_x = 0
        self._drag_y = 0
        self._tray_icon = None

        self._build()
        self._refresh_rules()

        if PYNPUT_AVAILABLE:
            start_global_listener(self)

        if TRAY_AVAILABLE:
            self._setup_tray()

    # ──────────────────────────────────────────
    #  SYSTEM TRAY
    # ──────────────────────────────────────────
    def _setup_tray(self):
        icon_img = _make_tray_icon(active=False)
        menu = pystray.Menu(
            pystray.MenuItem("Abrir AutoCaster", self._tray_show, default=True),
            pystray.MenuItem("Liga/Desliga loop", self._tray_toggle),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Fechar", self._tray_quit),
        )
        self._tray_icon = pystray.Icon("AutoCaster", icon_img, "AutoCaster", menu)
        t = threading.Thread(target=self._tray_icon.run, daemon=True)
        t.start()

    def _tray_show(self, icon=None, item=None):
        self.root.after(0, self._restore_window)

    def _tray_toggle(self, icon=None, item=None):
        self.root.after(0, lambda: toggle_loop(self))

    def _tray_quit(self, icon=None, item=None):
        self.root.after(0, self._on_close)

    def _update_tray_icon(self, active):
        if self._tray_icon and TRAY_AVAILABLE:
            self._tray_icon.icon = _make_tray_icon(active=active)

    def _restore_window(self):
        self.root.overrideredirect(False)
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.root.after(50, lambda: self.root.overrideredirect(True))

    # ──────────────────────────────────────────
    #  BUILD UI
    # ──────────────────────────────────────────
    def _build(self):
        # ── Barra de título customizada ──
        title_bar = tk.Frame(self.root, bg=SURFACE, height=40)
        title_bar.pack(fill="x")
        title_bar.bind("<ButtonPress-1>",  self._drag_start)
        title_bar.bind("<B1-Motion>",      self._drag_move)

        tk.Label(title_bar, text="⚡ AutoCaster", font=FONT_LG,
                 bg=SURFACE, fg=ACCENT).pack(side="left", padx=14)

        tk.Button(title_bar, text="✕", font=FONT, bg=SURFACE, fg=RED,
                  activebackground=RED, activeforeground=BG,
                  relief="flat", bd=0, padx=12, pady=0,
                  cursor="hand2", command=self._on_close).pack(side="right")

        tk.Button(title_bar, text="—", font=FONT, bg=SURFACE, fg=MUTED,
                  activebackground=BORDER, activeforeground=TEXT,
                  relief="flat", bd=0, padx=12, pady=0,
                  cursor="hand2", command=self._minimize).pack(side="right")

        tk.Frame(self.root, height=1, bg=BORDER).pack(fill="x")

        # ── Corpo ──
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=14)

        # ── Seção: Controle ──
        sec1 = self._section(body, "CONTROLE")
        sec1.pack(fill="x", pady=(0, 12))

        # Linha: tecla liga/desliga
        row_key = tk.Frame(sec1, bg=CARD)
        row_key.pack(fill="x", padx=12, pady=(0, 0))
        tk.Label(row_key, text="Liga/Desliga:", font=FONT,
                 bg=CARD, fg=MUTED).pack(side="left", padx=8, pady=8)
        self.toggle_key_label = tk.Label(row_key, text="Não definida",
                                          font=FONT, bg=CARD, fg=RED)
        self.toggle_key_label.pack(side="left")
        tk.Button(row_key, text="Mapear", font=FONT_SM, bg=BORDER, fg=ACCENT2,
                  activebackground=CARD, activeforeground=ACCENT2,
                  relief="flat", bd=0, padx=8, pady=3,
                  cursor="hand2",
                  command=self._map_toggle_key).pack(side="right", padx=8, pady=6)

        # Linha: status + botão
        row_status = tk.Frame(sec1, bg=CARD)
        row_status.pack(fill="x", padx=12, pady=(0, 0))

        self.status_dot = tk.Canvas(row_status, width=14, height=14,
                                     bg=CARD, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(10, 4), pady=8)
        self.status_dot.create_oval(2, 2, 12, 12, fill=MUTED, outline="", tags="dot")

        self.status_label = tk.Label(row_status, text="INATIVO",
                                      font=FONT, bg=CARD, fg=MUTED)
        self.status_label.pack(side="left")

        self.toggle_btn = tk.Button(
            row_status, text="▶  LIGAR", font=FONT,
            bg=BORDER, fg=GREEN,
            activebackground=CARD, activeforeground=GREEN,
            relief="flat", bd=0, padx=12, pady=5,
            cursor="hand2", command=lambda: toggle_loop(self))
        self.toggle_btn.pack(side="right", padx=8, pady=6)

        # Linha: intervalo entre regras
        row_gap = tk.Frame(sec1, bg=CARD)
        row_gap.pack(fill="x", padx=12, pady=(0, 10))
        tk.Label(row_gap, text="Intervalo entre regras:",
                 font=FONT, bg=CARD, fg=MUTED).pack(side="left", padx=8, pady=8)
        self.gap_var = tk.StringVar(value="0.0")
        gap_entry = tk.Entry(row_gap, textvariable=self.gap_var, font=FONT,
                              bg=BORDER, fg=ACCENT, insertbackground=ACCENT,
                              relief="flat", bd=0, width=6, justify="center")
        gap_entry.pack(side="left", padx=4)
        tk.Label(row_gap, text="s", font=FONT, bg=CARD, fg=MUTED).pack(side="left")
        self.gap_status = tk.Label(row_gap, text="", font=FONT_SM, bg=CARD, fg=GREEN)
        self.gap_status.pack(side="left", padx=6)

        def _apply_gap(*_):
            global rule_gap
            try:
                v = float(self.gap_var.get())
                assert v >= 0
                rule_gap = v
                self.gap_status.config(text="✓", fg=GREEN)
            except Exception:
                self.gap_status.config(text="✗", fg=RED)
        gap_entry.bind("<FocusOut>", _apply_gap)
        gap_entry.bind("<Return>",   _apply_gap)

        # ── Seção: Log ──
        sec_log = self._section(body, "STATUS")
        sec_log.pack(fill="x", pady=(0, 10))

        log_wrap = tk.Frame(sec_log, bg=BG, padx=12, pady=(0))
        log_wrap.pack(fill="x", padx=12, pady=(0, 10))

        self._log_label = tk.Label(
            log_wrap,
            text="Aguardando...",
            font=("Consolas", 10),
            bg=BG, fg=MUTED,
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._log_label.pack(fill="x", ipady=6, ipadx=8)

        # conecta callback do loop ao label
        def _on_log(msg):
            self.root.after(0, lambda m=msg: self._log_label.config(
                text=m,
                fg=GREEN  if "Executando" in m or "concluída" in m
                   else ACCENT if "pressionada" in m
                   else RED    if "CD" in m or "Aguardando" in m
                   else MUTED
            ))
        set_status_callback(_on_log)

        # ── Seção: Regras ──
        sec2 = self._section(body, "REGRAS")
        sec2.pack(fill="both", expand=True)

        # ── Botão Adicionar — empacotado ANTES da lista para sempre ficar visível ──
        add_btn = tk.Button(
            sec2,
            text="＋  Adicionar nova regra",
            font=FONT, bg=ACCENT2, fg=BG,
            activebackground="#5e35b1", activeforeground=BG,
            relief="flat", bd=0, pady=9,
            cursor="hand2", command=self._add_rule)
        add_btn.pack(fill="x", padx=12, pady=(2, 10), side="bottom")

        # Lista com scroll
        list_wrap = tk.Frame(sec2, bg=CARD)
        list_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 0))

        self._canvas = tk.Canvas(list_wrap, bg=CARD, highlightthickness=0)
        sb = tk.Scrollbar(list_wrap, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        self.rules_frame = tk.Frame(self._canvas, bg=CARD)
        self._rwin = self._canvas.create_window((0, 0), window=self.rules_frame, anchor="nw")

        def _on_cf(e):
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
            self._canvas.itemconfig(self._rwin, width=self._canvas.winfo_width())
        self.rules_frame.bind("<Configure>", _on_cf)
        self._canvas.bind("<Configure>",
                          lambda e: self._canvas.itemconfig(self._rwin, width=e.width))

    # ──────────────────────────────────────────
    #  HELPERS
    # ──────────────────────────────────────────
    def _section(self, parent, title):
        frame = tk.Frame(parent, bg=CARD)
        hdr   = tk.Frame(frame,  bg=CARD)
        hdr.pack(fill="x", pady=(8, 4))
        tk.Label(hdr, text=title, font=FONT_SM, bg=CARD, fg=MUTED).pack(side="left", padx=12)
        tk.Frame(hdr, height=1, bg=BORDER).pack(side="left", fill="x", expand=True, padx=6)
        return frame

    def _drag_start(self, e):
        self._drag_x = e.x_root - self.root.winfo_x()
        self._drag_y = e.y_root - self.root.winfo_y()

    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._drag_x}+{e.y_root - self._drag_y}")

    def update_status(self, running: bool):
        if running:
            self.status_dot.itemconfig("dot", fill=GREEN)
            self.status_label.config(text="ATIVO",   fg=GREEN)
            self.toggle_btn.config(text="■  DESLIGAR", fg=RED)
        else:
            self.status_dot.itemconfig("dot", fill=MUTED)
            self.status_label.config(text="INATIVO", fg=MUTED)
            self.toggle_btn.config(text="▶  LIGAR",   fg=GREEN)
            self._log_label.config(text="Aguardando...", fg=MUTED)
        self._update_tray_icon(running)

    # ──────────────────────────────────────────
    #  REGRAS
    # ──────────────────────────────────────────
    def _refresh_rules(self):
        for w in self.rules_frame.winfo_children():
            w.destroy()

        if not rules:
            tk.Label(self.rules_frame,
                     text="Nenhuma regra adicionada.\nClique em '＋ Adicionar nova regra' abaixo.",
                     font=FONT_SM, bg=CARD, fg=MUTED,
                     justify="center").pack(pady=24)
            return

        for i, rule in enumerate(rules):
            self._rule_row(i, rule)

    def _rule_row(self, idx, rule):
        bg = BORDER if idx % 2 == 0 else CARD
        row = tk.Frame(self.rules_frame, bg=bg)
        row.pack(fill="x", pady=1)

        tk.Label(row, text=f"#{idx+1}", font=FONT_SM,
                 bg=bg, fg=ACCENT2, width=3).pack(side="left", padx=(10, 4), pady=7)

        tk.Label(row,
                 text=f"Tecla: [{rule['key']}]   Press: {rule['press_time']}s   Espera: {rule['wait_time']}s",
                 font=FONT, bg=bg, fg=TEXT, anchor="w").pack(side="left", fill="x", expand=True)

        tk.Button(row, text="✎", font=FONT_SM, bg=bg, fg=ACCENT,
                  activebackground=CARD, activeforeground=ACCENT,
                  relief="flat", bd=0, padx=7, pady=3, cursor="hand2",
                  command=lambda i=idx: self._edit_rule(i)).pack(side="right", padx=2, pady=4)

        tk.Button(row, text="✕", font=FONT_SM, bg=bg, fg=RED,
                  activebackground=CARD, activeforeground=RED,
                  relief="flat", bd=0, padx=7, pady=3, cursor="hand2",
                  command=lambda i=idx: self._delete_rule(i)).pack(side="right", padx=(0, 6), pady=4)

    def _add_rule(self):
        def save(r):
            rules.append(r)
            self._refresh_rules()
        RuleDialog(self.root, on_save=save)

    def _edit_rule(self, idx):
        def save(r):
            rules[idx] = r
            # reseta cooldown da regra editada
            if idx < len(cooldown_until):
                cooldown_until[idx] = 0.0
            self._refresh_rules()
        RuleDialog(self.root, rule=rules[idx], on_save=save)

    def _delete_rule(self, idx):
        if messagebox.askyesno("Confirmar", f"Remover regra #{idx+1}?"):
            rules.pop(idx)
            if idx < len(cooldown_until):
                cooldown_until.pop(idx)
            self._refresh_rules()

    def _map_toggle_key(self):
        def save(k):
            global TOGGLE_KEY
            TOGGLE_KEY = k
            self.toggle_key_label.config(text=f"[ {k} ]", fg=ACCENT)
            if PYNPUT_AVAILABLE:
                start_global_listener(self)
        ToggleKeyDialog(self.root, on_save=save)

    # ──────────────────────────────────────────
    #  MINIMIZAR / FECHAR
    # ──────────────────────────────────────────
    def _minimize(self):
        """Minimiza para a barra de tarefas E para o system tray."""
        self.root.overrideredirect(False)
        self.root.iconify()
        # Garante que ao restaurar da barra de tarefas o overrideredirect volta
        def _on_map(e):
            if self.root.state() == "normal":
                self.root.after(50, lambda: self.root.overrideredirect(True))
                self.root.unbind("<Map>")
        self.root.bind("<Map>", _on_map)

    def _on_close(self):
        global is_running
        is_running = False
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()

# ─────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────
if __name__ == "__main__":
    missing = []
    if not PYNPUT_AVAILABLE:
        missing.append("pynput")
    if not TRAY_AVAILABLE:
        missing.append("pystray pillow")
    if missing:
        print("AVISO: dependências faltando. Instale com:")
        print(f"  pip install {' '.join(missing)}")
        print()

    app = AutoCasterApp()
    app.run()