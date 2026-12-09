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
class TalosFeedbackLoop:
    """
    Connects your LLM, the Windows Action Engine, and optional TalosTTS.
    Pass 1: LLM decides whether to output an [ACTION: ...] tag.
    Pass 2: Raw OS output is fed back to the LLM to generate a spoken summary.
    """

    SYSTEM_PROMPT = (
        "You are T.A.L.O.S., an intelligent Windows system assistant.\n"
        "You have access to these exact tools:\n"
        '- [ACTION: open_app("app_name")] -> Apps: notepad, calculator, terminal, powershell, explorer, task manager, paint\n'
        '- [ACTION: system_stats("component")] -> Components: "all", "cpu", "ram", "disk"\n'
        "- [ACTION: list_files()]\n"
        '- [ACTION: create_file("filename.txt", "text content")]\n'
        '- [ACTION: read_file("filename.txt")]\n'
        '- [ACTION: delete_file("filename.txt")]\n'
        "- [ACTION: get_time()]\n\n"
        "RULES:\n"
        "1. When the user asks you to perform a system task, output ONLY the [ACTION: ...] tag.\n"
        "2. When you receive a [SYSTEM_FEEDBACK] message, summarize what happened clearly and concisely in 1-2 spoken sentences without any tags."
    )

    def __init__(self, llm_generate_fn, tts_engine=None):
        """
        Args:
        llm_generate_fn: Callable taking messages (list of dicts) and returning a string.
        tts_engine: Optional TalosTTS instance for spoken output.
        """
        self.llm_generate = llm_generate_fn
        self.engine = TalosActionEngine()
        self.tts = tts_engine
        self.history = [{"role": "system", "content": self.SYSTEM_PROMPT}]

    def process_user_request(self, user_text):
        self.history.append({"role": "user", "content": user_text})
        # --- PASS 1: LLM INTENT & ACTION GENERATION ---
        first_reply = self.llm_generate(self.history)
        has_action, clean_text, system_result = self.engine.execute_from_text(
            first_reply
        )
        if not has_action:
            # Normal conversation (no OS action needed)
            self.history.append({"role": "assistant", "content": clean_text})
            self._speak(clean_text)
            return clean_text
        print(f"[ACTION EXECUTED] -> {system_result}")
        # --- PASS 2: FEEDBACK LOOP (LLM SUMMARIZES WHAT HAPPENED) ---
        self.history.append({"role": "assistant", "content": first_reply})
        self.history.append(
            {
                "role": "user",
                "content": (
                    f"[SYSTEM_FEEDBACK]: {system_result}\n"
                    "Summarize the result of this action concisely for the user."
                ),
            }
        )
        final_summary = self.llm_generate(self.history)
        self.history.append({"role": "assistant", "content": final_summary})
        self._speak(final_summary)
        return final_summary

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
            if "CPU Load:" in raw:
                return f"Diagnostic complete. {raw.replace('STATUS: SUCCESS | ', '')}"
            if "Created" in raw:
                return "I have created your mission log file and saved the notes inside your workspace."
            if "Launched" in raw:
                return "Calculator is now open on your screen."
            return f"Task completed: {raw}"
        # Pass 1: Emit structured action tags
        lower = last_msg.lower()
        if "stats" in lower or "cpu" in lower or "ram" in lower:
            return '[ACTION: system_stats("all")]'
        if "note" in lower or "create" in lower:
            return '[ACTION: create_file("mission_log.txt", "T.A.L.O.S. core systems verified.")]'
        if "calculator" in lower:
            return '[ACTION: open_app("calculator")]'
        return "Standing by for your command."

    talos = TalosFeedbackLoop(llm_generate_fn=mock_llm_backend)
    print("--- Test 1: Reading Live Windows Telemetry ---")
    talos.process_user_request("Check my system stats.")
    print("\n--- Test 2: Creating a Workspace File ---")
    talos.process_user_request("Create a note confirming core systems are verified.")
    print("\n--- Test 3: Launching a Windows App ---")
    talos.process_user_request("Open the calculator.")
