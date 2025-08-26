"""
Jarvis-like Assistant for Windows 7 (single-file)
Features:
 - Tkinter chat UI (conversation pane + input)
 - Optional OpenAI integration (paste API key in Settings)
 - Offline TTS via pyttsx3
 - Auto-save chat log (timestamped) and manual Export
 - Non-blocking (uses threading)
"""

import tkinter as tk
from tkinter import scrolledtext, simpledialog, filedialog, messagebox
import threading
import time
import json
import os
import sys
import queue
import datetime

# Optional imports (guarded)
try:
    import openai
    OPENAI_AVAILABLE = True
except Exception:
    OPENAI_AVAILABLE = False

try:
    import pyttsx3
    TTS_AVAILABLE = True
except Exception:
    TTS_AVAILABLE = False

# -----------------------
# Configuration / state
# -----------------------
APP_DIR = os.path.join(os.path.expanduser("~"), "JarvisAssistant")
os.makedirs(APP_DIR, exist_ok=True)
AUTO_SAVE_FILE = os.path.join(APP_DIR, "chat_backup.json")  # cumulative backup
SESSION_FILE_TEMPLATE = os.path.join(APP_DIR, "jarvis_session_{ts}.json")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")

state = {
    "api_key": None,
    "use_openai": False,
    "tts_enabled": TTS_AVAILABLE,
    "model": "gpt-3.5-turbo",
    "auto_save": True
}

# load settings if exist
if os.path.exists(SETTINGS_FILE):
    try:
        s = json.load(open(SETTINGS_FILE, "r", encoding="utf-8"))
        state.update(s)
    except Exception:
        pass

# chat message queue for thread-safe GUI updates
gui_queue = queue.Queue()

# chat log
chat_log = []  # list of {"role": "user"/"assistant", "text": "...", "ts": ...}

# initialize TTS engine lazily
tts_engine = None
if TTS_AVAILABLE:
    try:
        tts_engine = pyttsx3.init()
        # optionally, adjust voice rate slightly (comment/uncomment to change)
        rate = tts_engine.getProperty('rate')
        tts_engine.setProperty('rate', max(120, rate-10))
    except Exception:
        tts_engine = None

# -----------------------
# Helper functions
# -----------------------
def timestamp():
    return datetime.datetime.now().isoformat(sep=' ', timespec='seconds')

def save_settings():
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({k: state[k] for k in ("api_key","use_openai","tts_enabled","model","auto_save")}, f, indent=2)
    except Exception as e:
        print("Failed to save settings:", e)

def append_log(role, text):
    entry = {"role": role, "text": text, "ts": timestamp()}
    chat_log.append(entry)
    if state.get("auto_save", True):
        try:
            # append to cumulative file (read existing)
            data = []
            if os.path.exists(AUTO_SAVE_FILE):
                try:
                    data = json.load(open(AUTO_SAVE_FILE, "r", encoding="utf-8"))
                except Exception:
                    data = []
            data.append(entry)
            with open(AUTO_SAVE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print("Auto-save failed:", e)

def export_session():
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = SESSION_FILE_TEMPLATE.format(ts=ts)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(chat_log, f, ensure_ascii=False, indent=2)
        messagebox.showinfo("Exported", f"Session exported to:\n{path}")
    except Exception as e:
        messagebox.showerror("Export Failed", str(e))

# Minimal local fallback responder (if no API key)
def simple_local_responder(prompt):
    # try to handle a few things locally, otherwise be generic
    lower = prompt.strip().lower()
    if lower in ("hi", "hello", "hey", "hai"):
        return "Hello! I'm Jarvis. Paste an OpenAI API key in Settings to enable richer answers."
    if "time" in lower and ("what" in lower or "current" in lower):
        return "Current time: " + timestamp()
    if lower.startswith("search:"):
        return "I can't browse right now. If you want web answers, add an OpenAI API key in Settings."
    # fallback: echo with polite phrase
    return "You said: " + prompt + "\n(For better answers, configure an API key in Settings.)"

# Function to call OpenAI ChatCompletion (if available)
def openai_chat_response(prompt, model=None, api_key=None):
    if not OPENAI_AVAILABLE:
        raise RuntimeError("openai package not installed")
    if api_key:
        openai.api_key = api_key
    if not openai.api_key:
        raise RuntimeError("OpenAI API key not set")
    if model is None:
        model = state.get("model", "gpt-3.5-turbo")
    # using ChatCompletion API
    messages = [{"role":"system", "content":"You are Jarvis — friendly, concise assistant. Keep answers clear."},
                {"role":"user","content":prompt}]
    resp = openai.ChatCompletion.create(model=model, messages=messages, temperature=0.4, max_tokens=800)
    # extract
    choice = resp.choices[0].message.content.strip()
    return choice

def speak_text(text):
    if not state.get("tts_enabled", False):
        return
    if tts_engine is None:
        return
    def _speak():
        try:
            tts_engine.say(text)
            tts_engine.runAndWait()
        except Exception as e:
            print("TTS error:", e)
    threading.Thread(target=_speak, daemon=True).start()

# Worker: handle sending user prompt and getting response
def handle_user_prompt(prompt, update_ui_callback):
    append_log("user", prompt)
    gui_queue.put(("display", "You", prompt, timestamp()))
    try:
        if state.get("use_openai", False) and state.get("api_key"):
            try:
                reply = openai_chat_response(prompt, model=state.get("model"), api_key=state.get("api_key"))
            except Exception as e:
                # gracefully degrade to fallback responder
                reply = ("(OpenAI error: {})\nFalling back to local response.\n\n".format(e) 
                         + simple_local_responder(prompt))
        else:
            reply = simple_local_responder(prompt)
    except Exception as e:
        reply = f"Internal error: {e}"
    append_log("assistant", reply)
    gui_queue.put(("display", "Jarvis", reply, timestamp()))
    if state.get("tts_enabled", False):
        speak_text(reply)

# -----------------------
# GUI (tkinter)
# -----------------------
class JarvisApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Jarvis Assistant")
        self.root.geometry("740x520")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        # top menu
        menubar = tk.Menu(root)
        settings_menu = tk.Menu(menubar, tearoff=0)
        settings_menu.add_command(label="Settings (API key / Options)", command=self.open_settings)
        settings_menu.add_command(label="Export session (save now)", command=export_session)
        settings_menu.add_separator()
        settings_menu.add_command(label="Open auto-save folder", command=self.open_app_dir)
        menubar.add_cascade(label="File", menu=settings_menu)
        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="About", command=self.show_about)
        menubar.add_cascade(label="Help", menu=help_menu)
        root.config(menu=menubar)

        # conversation area
        self.txt_area = scrolledtext.ScrolledText(root, wrap=tk.WORD, state="disabled", font=("Segoe UI", 10))
        self.txt_area.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6,0))

        # bottom frame with entry and buttons
        bottom = tk.Frame(root)
        bottom.pack(fill=tk.X, padx=6, pady=6)
        self.entry_var = tk.StringVar()
        self.entry = tk.Entry(bottom, textvariable=self.entry_var, font=("Segoe UI", 11))
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0,6))
        self.entry.bind("<Return>", self.on_send)

        self.send_btn = tk.Button(bottom, text="Send", width=10, command=self.on_send)
        self.send_btn.pack(side=tk.LEFT)

        self.speak_var = tk.BooleanVar(value=state.get("tts_enabled", False))
        self.speak_chk = tk.Checkbutton(bottom, text="Speak replies", variable=self.speak_var, command=self.toggle_tts)
        self.speak_chk.pack(side=tk.LEFT, padx=(6,0))

        # status bar
        self.status = tk.Label(root, text="Ready", anchor="w")
        self.status.pack(fill=tk.X, side=tk.BOTTOM)

        # schedule queue consumer
        self.root.after(200, self.process_queue)

        # welcome message
        self.print_message("Jarvis", "Hello — I'm Jarvis. Type something or paste an API key in File → Settings to enable advanced answers.\n")

    def print_message(self, who, text, ts=None):
        if ts is None:
            ts = timestamp()
        self.txt_area.configure(state="normal")
        self.txt_area.insert(tk.END, f"[{ts}] {who}: {text}\n\n")
        self.txt_area.see(tk.END)
        self.txt_area.configure(state="disabled")

    def on_send(self, event=None):
        prompt = self.entry_var.get().strip()
        if not prompt:
            return
        self.entry_var.set("")
        # disable send while processing
        self.send_btn.config(state="disabled")
        self.status.config(text="Processing...")
        # start worker thread
        t = threading.Thread(target=self.worker_thread, args=(prompt,), daemon=True)
        t.start()

    def worker_thread(self, prompt):
        handle_user_prompt(prompt, None)
        # after done, re-enable via queue
        gui_queue.put(("done",))

    def process_queue(self):
        try:
            while True:
                item = gui_queue.get_nowait()
                if item[0] == "display":
                    _, who, text, ts = item
                    self.print_message(who, text, ts)
                elif item[0] == "done":
                    self.send_btn.config(state="normal")
                    self.status.config(text="Ready")
                else:
                    pass
        except queue.Empty:
            pass
        self.root.after(200, self.process_queue)

    def open_settings(self):
        # small dialog window for settings
        dlg = tk.Toplevel(self.root)
        dlg.title("Settings")
        dlg.geometry("420x260")
        dlg.transient(self.root)
        dlg.grab_set()

        # API key
        tk.Label(dlg, text="OpenAI API key (optional):").pack(anchor="w", padx=8, pady=(8,0))
        api_var = tk.StringVar(value=state.get("api_key") or "")
        api_entry = tk.Entry(dlg, textvariable=api_var, show="*" ,width=60)
        api_entry.pack(anchor="w", padx=8, pady=(0,6))

        use_openai_var = tk.BooleanVar(value=state.get("use_openai", False))
        tk.Checkbutton(dlg, text="Use OpenAI (when API key provided)", variable=use_openai_var).pack(anchor="w", padx=8)

        tk.Label(dlg, text="Model (if using OpenAI):").pack(anchor="w", padx=8, pady=(8,0))
        model_var = tk.StringVar(value=state.get("model","gpt-3.5-turbo"))
        model_entry = tk.Entry(dlg, textvariable=model_var, width=40)
        model_entry.pack(anchor="w", padx=8, pady=(0,6))

        tts_var = tk.BooleanVar(value=state.get("tts_enabled", False))
        tk.Checkbutton(dlg, text="Enable Text-to-Speech (pyttsx3)", variable=tts_var).pack(anchor="w", padx=8, pady=(6,0))

        auto_save_var = tk.BooleanVar(value=state.get("auto_save", True))
        tk.Checkbutton(dlg, text="Auto-save chat to file", variable=auto_save_var).pack(anchor="w", padx=8, pady=(6,0))

        def save_and_close():
            state["api_key"] = api_var.get().strip() or None
            state["use_openai"] = bool(use_openai_var.get()) and bool(state["api_key"])
            state["model"] = model_var.get().strip() or "gpt-3.5-turbo"
            state["tts_enabled"] = bool(tts_var.get())
            state["auto_save"] = bool(auto_save_var.get())
            save_settings()
            messagebox.showinfo("Saved", "Settings saved.")
            self.speak_chk.var = None
            self.speak_var.set(state["tts_enabled"])
            dlg.destroy()

        btn_frame = tk.Frame(dlg)
        btn_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        tk.Button(btn_frame, text="Save", command=save_and_close).pack(side=tk.RIGHT)
        tk.Button(btn_frame, text="Cancel", command=dlg.destroy).pack(side=tk.RIGHT, padx=(0,6))

    def toggle_tts(self):
        state["tts_enabled"] = bool(self.speak_var.get())
        save_settings()

    def show_about(self):
        messagebox.showinfo("About Jarvis", "Jarvis-like assistant (local Python). Auto-saves chat to:\n" + APP_DIR)

    def open_app_dir(self):
        try:
            if sys.platform.startswith("win"):
                os.startfile(APP_DIR)
            else:
                messagebox.showinfo("Open folder", APP_DIR)
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def on_close(self):
        if messagebox.askyesno("Exit", "Export this session before exit?"):
            export_session()
        self.root.destroy()

# -----------------------
# Main
# -----------------------
def main():
    root = tk.Tk()
    app = JarvisApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()
