import os
import re
import ast
import time
import shutil
import ctypes
import datetime
import subprocess
from ctypes import wintypes

# ==============================================================================================
# 1. NATIVE WINDOWS TELEMETRY (ZERO-DEPENDENCY KERNEL32.DLL BRIDGE)
# ================================================================================================


class WindowsSystemTelemetry:
    """Reads live RAM, CPU load, and disk space directly from Windows APIs."""

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("sullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    @classmethod
    def get_ram_stats(cls):
        mem = cls.MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(cls.MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))

        total_gb = mem.ullTotalPhys / (1024**3)
        avail_gb = mem.ullAvailPhys / (1024**3)
        used_gb = total_gb - avail_gb
        return f"RAM Usage: {mem.dwMemoryLoad}% ({used_gb:.1f} GB used of {total_gb:.1f} GB total)."

    @classmethod
    def get_cpu_load(cls, sample_sec=0.25):
        def _times():
            idle, kernel, user = cls.FILETIME(), cls.FILETIME(), cls.FILETIME()
            ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            )
            i = (idle.dwHighDateTime << 32) | idle.dwLowDateTime
            k = (kernel.dwHighDateTime << 32) | kernel.dwLowDateTime
            u = (user.dwHighDateTime << 32) | user.dwLowDateTime
            return i, k + u

        idle1, total1 = _times()
        time.sleep(sample_sec)
        idle2, total2 = _times()

        total_delta = max(1, total2 - total1)
        idle_delta = idle2 - idle1
        cpu_pct = 100.0 * (1.0 - (idle_delta / total_delta))
        return f"CPU Load: {cpu_pct:.1f}%."

    @classmethod
    def get_disk_stats(cls, drive="C:\\"):
        total, used, free = shutil.disk_usage(drive)
        total_gb = total / (1024**3)
        free_gb = free / (1024**3)
        used_pct = (used / total) * 100.0
        return f"Drive {drive} Storage: {used_pct:.1f}% full ({free_gb:.1f} GB free of {total_gb:.1f} GB)."


# =====================================================================
# 2. WINDOWS ACTION REGISTRY & SANDBOXED FILE MANAGER
# =====================================================================
class TalosActionEngine:
    """
    Parses [ACTION: func(arg1, arg2)] tags from LLM responses, executes
    approved Windows tools safely, and returns structured system results.
    """

    def __init__(self, workspace_dir="talos_workspace"):
        self.workspace_dir = os.path.abspath(workspace_dir)
        os.makedirs(self.workspace_dir, exist_ok=True)

        # Strict whitelist of callable tools
        self.tools = {
            "open_app": self.open_app,
            "system_stats": self.system_stats,
            "list_files": self.list_files,
            "create_file": self.create_file,
            "read_file": self.read_file,
            "delete_file": self.delete_file,
            "get_time": self.get_time,
        }

        # Approved Windows executables (prevents arbitrary command execution)
        self.allowed_apps = {
            "notepad": ["notepad.exe"],
            "calculator": ["calc.exe"],
            "terminal": ["cmd.exe"],
            "powershell": ["powershell.exe"],
            "explorer": ["explorer.exe"],
            "task manager": ["taskmgr.exe"],
            "paint": ["mspaint.exe"],
            "browser": ["cmd.exe", "/c", "start", "https://"],
        }

    def _safe_path(self, filename):
        """Restricts all file actions inside `talos_workspace` to prevent accidental OS damage."""
        clean_name = os.path.basename(filename.strip())
        if not clean_name:
            raise ValueError("Invalid filename provided.")
        return os.path.join(self.workspace_dir, clean_name)

    # --- TOOL 1: OPEN WINDOWS APPS ---
    def open_app(self, app_name):
        key = app_name.lower().strip()
        cmd = self.allowed_apps.get(key)
        if not cmd:
            available = ", ".join(self.allowed_apps.keys())
            return f"STATUS: FAILED | Application '{app_name}' is not approved. Available apps: {available}."

        try:
            creation_flags = (
                subprocess.CREATE_NEW_CONSOLE
                if key in ("terminal", "powershell")
                else 0
            )
            subprocess.Popen(cmd, creationflags=creation_flags)
            return f"STATUS: SUCCESS | Launched Windows application '{key}'."
        except Exception as e:
            return f"STATUS: ERROR | Failed to launch '{key}': {e}"

    # --- TOOL 2: READ WINDOWS SYSTEM STATS ---
    def system_stats(self, component="all"):
        comp = component.lower().strip()
        try:
            if comp == "cpu":
                return f"STATUS: SUCCESS | {WindowsSystemTelemetry.get_cpu_load()}"
            elif comp == "ram":
                return f"STATUS: SUCCESS | {WindowsSystemTelemetry.get_ram_stats()}"
            elif comp == "disk":
                return f"STATUS: SUCCESS | {WindowsSystemTelemetry.get_disk_stats()}"
            else:
                cpu = WindowsSystemTelemetry.get_cpu_load()
                ram = WindowsSystemTelemetry.get_ram_stats()
                disk = WindowsSystemTelemetry.get_disk_stats()
                return f"STATUS: SUCCESS | {cpu} {ram} {disk}"
        except Exception as e:
            return f"STATUS: ERROR | Telemetry read failed: {e}"

    # --- TOOL 3: SANDBOXED FILE MANAGEMENT ---
    def list_files(self):
        files = os.listdir(self.workspace_dir)
        if not files:
            return "STATUS: SUCCESS | The workspace directory is currently empty."
        return (
            f"STATUS: SUCCESS | Files in workspace ({len(files)}): {', '.join(files)}."
        )

    def create_file(self, filename, content=""):
        try:
            path = self._safe_path(filename)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            return f"STATUS: SUCCESS | Created '{os.path.basename(path)}' ({len(content)} characters written)."
        except Exception as e:
            return f"STATUS: ERROR | Could not create file: {e}"

    def read_file(self, filename):
        try:
            path = self._safe_path(filename)
            if not os.path.exists(path):
                return (
                    f"STATUS: FAILED | File '{os.path.basename(path)}' does not exist."
                )
            with open(path, "r", encoding="utf-8") as f:
                data = f.read(1500)  # Cap read length so LLM context stays clean
            return f"STATUS: SUCCESS | Contents of '{os.path.basename(path)}': {data}"
        except Exception as e:
            return f"STATUS: ERROR | Could not read file: {e}"

    def delete_file(self, filename):
        try:
            path = self._safe_path(filename)
            if not os.path.exists(path):
                return f"STATUS: FAILED | File '{os.path.basename(path)}' not found."
            os.remove(path)
            return (
                f"STATUS: SUCCESS | Deleted '{os.path.basename(path)}' from workspace."
            )
        except Exception as e:
            return f"STATUS: ERROR | Could not delete file: {e}"

    def get_time(self):
        now = datetime.datetime.now().strftime("%I:%M %p on %A, %B %d, %Y").lstrip("0")
        return f"STATUS: SUCCESS | Current system clock: {now}."

    # --- SAFE ARGUMENT PARSER & DISPATCHER ---
    def _parse_args(self, raw_arg_str):
        """Safely parses comma-separated literal arguments without using eval()."""
        raw_arg_str = raw_arg_str.strip()
        if not raw_arg_str:
            return []
        try:
            parsed = ast.literal_eval(f"({raw_arg_str},)")
            return list(parsed)
        except Exception:
            return [raw_arg_str.strip('"').strip("'")]

    def execute_from_text(self, llm_text):
        """
        Scans LLM output for `[ACTION: tool_name(arg1, arg2)]`.
        Returns (has_action, clean_text, system_result).
        """
        pattern = r"\[ACTION:\s*([a-zA-Z0-9_]+)\((.*?)\)\]"
        match = re.search(pattern, llm_text, flags=re.DOTALL)

        if not match:
            return False, llm_text.strip(), None

        func_name = match.group(1)
        raw_args = match.group(2)
        clean_text = re.sub(pattern, "", llm_text, flags=re.DOTALL).strip()

        if func_name not in self.tools:
            return True, clean_text, f"STATUS: ERROR | Unknown tool '{func_name}'."

        args = self._parse_args(raw_args)
        try:
            result = self.tools[func_name](*args)
        except TypeError as e:
            result = f"STATUS: ERROR | Wrong arguments for '{func_name}': {e}"

        return True, clean_text, result


# =====================================================================
# 3. TWO-PASS LLM FEEDBACK LOOP (INTENT -> ACTION -> SUMMARY)
# =====================================================================

class LocalLLMAdapter:
    """
    Zero-dependency adapter connecting your local LLM to TalosFeedbackLoop.
    Supports:
      - Local HTTP servers (e.g., Ollama / llama.cpp server) via built-in urllib
      - Local Python callables (e.g., your custom PyTorch model or llama-cpp-python)
    """
    @staticmethod
    def from_local_http(endpoint_url="http://127.0.0", model_name="llama3"):
        import json
        import urllib.request

        def _generate(messages):
            payload = json.dumps({
                "model": model_name,
                "messages": messages,
                "stream": False
            }).encode("utf-8")

            req = urllib.request.Request(
                endpoint_url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["message"]["content"].strip()

        return _generate

    @staticmethod
    def from_custom_model(generate_text_fn):
        """
        Wraps a custom local model function `generate_text_fn(prompt_str) -> str`
        by formatting chat history into a single prompt string.
        """
        def _generate(messages):
            formatted = []
            for m in messages:
                role = m["role"].upper()
                formatted.append(f"{role}: {m['content']}")
            formatted.append("ASSISTANT:")
            return generate_text_fn("\n".join(formatted)).strip()

        return _generate

class WindowNativeTTS:
    """ZZero-dependency Windoes Speech API (SAPI) wrapper using PowerShell."""
    def speak_async(self, text):
        safe_text = text.replace("'", "''")
        cmd = [
            "powershell", "-Command",
            f"Add-Type -AssemblyName System.Speech; "
            f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{safe_text}')"
        ]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)







class TalosFeedbackLoop:
    """
    Connects your LLM, the Windows Action Engine, a destructive-action
    confirmation gate, and optional TalosTTS.
    """
    SYSTEM_PROMPT = (
        "You are T.A.L.O.S., an intelligent Windows system assistant.\n"
        "You have access to these exact tools:\n"
        '- [ACTION: open_app("app_name")] -> Apps: notepad, calculator, terminal, powershell, explorer, task manager, paint\n'
        '- [ACTION: system_stats("component")] -> Components: "all", "cpu", "ram", "disk"\n'
        '- [ACTION: list_files()]\n'
        '- [ACTION: create_file("filename.txt", "text content")]\n'
        '- [ACTION: read_file("filename.txt")]\n'
        '- [ACTION: delete_file("filename.txt")]\n'
        '- [ACTION: get_time()]\n\n'
        "RULES:\n"
        "1. When the user asks you to perform a system task, output ONLY the [ACTION: ...] tag.\n"
        "2. When you receive a [SYSTEM_FEEDBACK] message, summarize what happened clearly and concisely in 1-2 spoken sentences without any tags."
    )

    def __init__(self, llm_generate_fn, tts_engine=None, require_confirmation=None):
        self.llm_generate = llm_generate_fn
        self.engine = TalosActionEngine()
        self.tts = tts_engine
        self.history = [{"role": "system", "content": self.SYSTEM_PROMPT}]

        # Tools that require spoken/text confirmation before running
        self.require_confirmation = (
            set(require_confirmation)
            if require_confirmation is not None
            else {"delete_file"}
        )
        self._pending_action = None

    def _run_action_and_summarize(self, raw_action_tag):
        """Executes a verified action tag and feeds the OS result back to the LLM."""
        _, _, system_result = self.engine.execute_from_text(raw_action_tag)
        print(f"[ACTION EXECUTED] -> {system_result}")

        self.history.append({"role": "assistant", "content": raw_action_tag})
        self.history.append({
            "role": "user",
            "content": (
                f"[SYSTEM_FEEDBACK]: {system_result}\n"
                "Summarize the result of this action concisely for the user."
            )
        })

        final_summary = self.llm_generate(self.history)
        self.history.append({"role": "assistant", "content": final_summary})
        self._speak(final_summary)
        return final_summary

    def process_user_request(self, user_text):
        clean_input = user_text.strip().lower()

        # --- GATE CHECK: HANDLE PENDING CONFIRMATION FIRST ---
        if self._pending_action is not None:
            pending_tag, desc = self._pending_action
            self._pending_action = None

            if clean_input in {"yes", "y", "confirm", "do it", "proceed", "approved"}:
                return self._run_action_and_summarize(pending_tag)
            else:
                cancel_msg = f"Cancelled {desc}. No changes were made."
                self.history.append({"role": "user", "content": user_text})
                self.history.append({"role": "assistant", "content": cancel_msg})
                self._speak(cancel_msg)
                return cancel_msg

        self.history.append({"role": "user", "content": user_text})

        # --- PASS 1: LLM INTENT & ACTION GENERATION ---
        first_reply = self.llm_generate(self.history)
        match = re.search(r'\[ACTION:\s*([a-zA-Z0-9_]+)\((.*?)\)\]', first_reply, flags=re.DOTALL)

        if not match:
            clean_text = first_reply.strip()
            self.history.append({"role": "assistant", "content": clean_text})
            self._speak(clean_text)
            return clean_text

        func_name = match.group(1)
        raw_args = match.group(2).strip()
        action_tag = match.group(0)

        # --- INTERCEPT DESTRUCTIVE ACTIONS FOR CONFIRMATION ---
        if func_name in self.require_confirmation:
            desc = f"{func_name}({raw_args})"
            self._pending_action = (action_tag, desc)
            prompt_msg = f"Warning: Confirm execution of {func_name} on {raw_args or 'target'}. Say confirm or cancel."
            self._speak(prompt_msg)
            return prompt_msg

        # --- PASS 2: EXECUTE & SUMMARIZE ---
        return self._run_action_and_summarize(action_tag)

    def _speak(self, text):
        print(f"[T.A.L.O.S.]: {text}")
        if self.tts is not None:
            self.tts.speak_async(text)



# =====================================================================
# 4. STANDALONE DIAGNOSTIC TEST (SIMULATED LLM)
# =====================================================================

if __name__ == "__main__":

    def mock_llm_backend(messages):
        """Simulates your local LLM responding to user prompts and [SYSTEM_FEEDBACK]."""
        last_msg = messages[-1]["content"]
        # Pass 2: Summarize raw system output naturally
        if last_msg.startswith("[SYSTEM_FEEDBACK]:"):
            raw = last_msg.split("\n")[0].replace("[SYSTEM_FEEDBACK]: ", "")
            return f"Action complete. {raw.replace('STATUS: SUCCESS | ', '')}"
        
        # Pass 1: Emit structured action tags
        lower = last_msg.lower()
        if "delete" in lower:
            return '[ACTION: delete_file("mission_log.txt")]'
        if "create" in lower:
            return '[ACTION: create_file("mission_log.txt", "Temporary diagnostic log.")]'
        return "standing by."

    talos = TalosFeedbackLoop(llm_generate_fn=mock_llm_backend,
                              tts_engine=WindowNativeTTS()
    )
    print("--- Step 1: Create a test file ---")
    talos.process_user_request("Create a mission log file.")
    print("\n--- Step 2: Request destructive delete (trigger gate) ---")
    talos.process_user_request("Delete mission_log.txt")
    print("\n--- Step 3: Confirm action ---")
    talos.process_user_request("Confirm.")