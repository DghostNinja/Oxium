#!/usr/bin/env python3

import requests
import json
import os
import sys
import signal
import readline
import subprocess
import threading
import termios
import tty
from pathlib import Path
from datetime import datetime
from queue import Queue, Empty

# ================= CONFIG ===================
API_BASE = "https://conviction-vendors-eight-fat.trycloudflare.com/v1"
MODEL = "Qwen2.5-Coder-7B-Instruct-AWQ"
TIMEOUT = 600
MAX_FILES = 40
MAX_FILE_SIZE = 200_000
HISTORY_FILE = os.path.expanduser("~/.agent_history")
STATE_FILE = ".agent_state.json"
# ===========================================

# ---------- interrupt handling ----------
_interrupted = False
_key_queue = Queue()

def _key_listener():
    old_settings = termios.tcgetattr(sys.stdin.fileno())
    try:
        tty.setcbreak(sys.stdin.fileno())
        while True:
            ch = sys.stdin.read(1)
            _key_queue.put(ch)
            if ch == '\x1b':
                _interrupted = True
                break
    finally:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_settings)

# ---------- readline setup ----------
try:
    readline.read_history_file(HISTORY_FILE)
except FileNotFoundError:
    pass
readline.set_history_length(2000)

def save_history():
    try:
        readline.write_history_file(HISTORY_FILE)
    except:
        pass

# ---------- tab completion ----------
COMMANDS_WITH_PATH = ["cat", "write", "replace"]

def path_completer(text, state):
    """
    Autocomplete file/directory names for commands that take paths.
    """
    buffer = readline.get_line_buffer()
    tokens = buffer.strip().split()
    if not tokens:
        return None
    cmd = tokens[0]
    if cmd not in COMMANDS_WITH_PATH:
        return None
    fragment = tokens[-1] if len(tokens) > 1 else ""
    matches = [str(p) for p in Path(".").rglob(f"{fragment}*") if p.exists()]
    matches.sort()
    try:
        return matches[state]
    except IndexError:
        return None

readline.set_completer(path_completer)
readline.parse_and_bind("tab: complete")

# ---------- signal handling ----------
def handler(sig, frame):
    print("\nExiting...")
    save_history()
    sys.exit(0)
signal.signal(signal.SIGINT, handler)

# ---------- change tracking ----------
CHANGE_LOG = []
CURRENT_CONVERSATION = []
PARTIAL_REPLY = ""

def log_change(entry):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    CHANGE_LOG.append(f"[{timestamp}] {entry}")

def save_state():
    try:
        state = {
            "change_log": CHANGE_LOG,
            "conversation": CURRENT_CONVERSATION,
            "partial_reply": PARTIAL_REPLY
        }
        Path(STATE_FILE).write_text(json.dumps(state, indent=2))
    except Exception as e:
        pass

def load_state():
    global CHANGE_LOG, CURRENT_CONVERSATION, PARTIAL_REPLY
    try:
        if Path(STATE_FILE).exists():
            state = json.loads(Path(STATE_FILE).read_text())
            CHANGE_LOG = state.get("change_log", [])
            CURRENT_CONVERSATION = state.get("conversation", [])
            PARTIAL_REPLY = state.get("partial_reply", "")
            return True
    except Exception as e:
        pass
    return False

# --------- filesystem helpers ----------
def project_tree(root=".", depth=4):
    out = []
    root = Path(root)
    for p in root.rglob("*"):
        try:
            rel = p.relative_to(root)
            if len(rel.parts) > depth:
                continue
            if ".git" in rel.parts or "__pycache__" in rel.parts:
                continue
            out.append(str(rel))
        except:
            pass
    return "\n".join(out[:400])

def load_files():
    files = []
    count = 0
    for p in Path(".").rglob("*"):
        if not p.is_file(): continue
        if p.stat().st_size > MAX_FILE_SIZE: continue
        if any(x in str(p) for x in [".git", "__pycache__", "node_modules", ".venv"]):
            continue
        try:
            content = p.read_text(errors="ignore")
            files.append(f"# FILE: {p}\n{content}")
            count += 1
            if count >= MAX_FILES: break
        except:
            pass
    return "\n".join(files)

def read_file(path):
    try:
        return Path(path).read_text(errors="ignore")
    except FileNotFoundError:
        return None

def write_file(path, content):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(content)
        log_change(f"Modified file: {path}")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error writing file '{path}': {e}"

def create_directory(path):
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
        log_change(f"Created directory: {path}")
        return f"Created directory: {path}"
    except Exception as e:
        return f"Error creating directory '{path}': {e}"

def parse_and_execute_output(output):
    """
    Parse model output for file/directory creation commands and execute them.
    Recognizes patterns like:
    - create file: <path>
    - create folder: <path>
    - create directory: <path>
    - file: <path>
    - folder: <path>
    """
    results = []
    lines = output.split('\n')
    i = 0
    while i < len(lines):
        line = lines[i].strip().lower()
        
        if line.startswith('create file:') or line.startswith('file:'):
            path = line.split(':', 1)[1].strip()
            content_lines = []
            i += 1
            while i < len(lines) and not lines[i].strip().lower().startswith(('create file:', 'create folder:', 'create directory:', 'file:', 'folder:', 'directory:')):
                content_lines.append(lines[i])
                i += 1
            content = '\n'.join(content_lines)
            if content_lines and not any(l.strip().lower().startswith(('create file:', 'create folder:', 'create directory:', 'file:', 'folder:', 'directory:')) for l in content_lines):
                result = write_file(path, content)
                results.append(result)
                i -= 1
        
        elif line.startswith('create folder:') or line.startswith('create directory:') or line.startswith('folder:') or line.startswith('directory:'):
            path = line.split(':', 1)[1].strip()
            result = create_directory(path)
            results.append(result)
        
        i += 1
    
    if results:
        print("\n[Executing file operations...]")
        for result in results:
            print(f"  {result}")
    
    return results

# ---------- dev tools ----------
def run_tests():
    try:
        result = subprocess.run(["pytest"], capture_output=True, text=True)
        log_change("Executed unit tests (pytest)")
        return result.stdout + result.stderr
    except Exception as e:
        return f"Error running tests: {e}"

def install_package(package):
    try:
        subprocess.run(["pip", "install", package])
        log_change(f"Installed dependency: {package}")
        return f"Installed: {package}"
    except Exception as e:
        return f"Error installing package '{package}': {e}"

def uninstall_package(package):
    try:
        subprocess.run(["pip", "uninstall", "-y", package])
        log_change(f"Uninstalled dependency: {package}")
        return f"Uninstalled: {package}"
    except Exception as e:
        return f"Error uninstalling package '{package}': {e}"

def search_replace(pattern, replacement):
    try:
        modified = 0
        for p in Path(".").rglob("*"):
            if p.is_file() and p.stat().st_size < MAX_FILE_SIZE:
                try:
                    content = p.read_text(errors="ignore")
                    if pattern in content:
                        p.write_text(content.replace(pattern, replacement))
                        modified += 1
                except:
                    pass
        log_change(f"Search & replace: '{pattern}' -> '{replacement}' in {modified} files")
        return f"Replaced in {modified} files"
    except Exception as e:
        return f"Error performing search & replace: {e}"

def generate_agent_md():
    try:
        content = f"""# Agent Development Log

Generated on: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

## Summary

This AGENT.md was automatically generated by the autonomous coding agent.
It documents all modifications, enhancements, and operations performed
during the development session.

## Project Tree

{project_tree()}

## Changes Performed

"""
        if not CHANGE_LOG:
            content += "No tracked changes yet.\n"
        else:
            content += "\n".join(f"- {x}" for x in CHANGE_LOG)
        content += """

## Conversation History

"""
        if not CURRENT_CONVERSATION:
            content += "No conversation history saved.\n"
        else:
            for msg in CURRENT_CONVERSATION:
                role = msg.get("role", "unknown").upper()
                content_text = msg.get("content", "")
                content += f"### {role}\n{content_text}\n\n"
        
        content += """
## Notes

- This file is autogenerated.
- Use this AGENT.md as a development activity log.
- Safe to regenerate at any time.

"""
        Path("AGENT.md").write_text(content)
        log_change("Generated AGENT.md")
        return "AGENT.md generated successfully"
    except Exception as e:
        return f"Error generating AGENT.md: {e}"

# ---------- help module ----------
def show_help():
    help_text = """
vLLM Local Coding Agent - Features & Commands

General:
  ls                       - List files in the current directory
  tree                     - Show project tree (limited depth)
  reset                    - Reset the conversation with the model
  innit / /innit           - Generate AGENT.md summarizing changes
  continue / cont          - Continue from interrupted conversation

File Operations:
  cat <filename>           - Display contents of a file
  write <filename>         - Write content to a file
                             (enter multiple lines, type ':wq' to save)
  replace <old> <new>      - Search & replace text across files

Development Tools:
  test                     - Run unit tests (pytest)
  pip install <package>    - Install Python dependency
  pip uninstall <package>  - Uninstall Python dependency

Interactive Features:
  Arrow keys               - Navigate previous commands
  Backspace                - Edit command
  Tab                      - Autocomplete file/directory names
  ESC                      - Interrupt model output mid-stream
  Ctrl+C                   - Exit the agent

Model Interaction:
  Any other input is sent to the language model for interactive coding assistance
  The model can create files and folders automatically using:
  - create file: <path>
  - create folder: <path>
  The model has full visibility of your project files and structure
"""
    print(help_text)

# ---------- model system prompt ----------
SYSTEM_PROMPT = f"""
You are a senior software engineer and autonomous coding agent.

You can see the entire project filesystem.
Behave like a professional coding assistant.
Avoid markdown formatting unless code blocks are required.
Write clearly and concisely.

You can create files and folders using these commands:
- create file: <path>
  (followed by the file content on subsequent lines)
- create folder: <path>
- create directory: <path>

When creating files, structure the content properly and organize code according to best practices.
Use appropriate folder structures for the project type.

Project tree:
{project_tree()}

Project files:
{load_files()}
"""

messages = [{"role": "system", "content": SYSTEM_PROMPT}]
CURRENT_CONVERSATION.append({"role": "system", "content": SYSTEM_PROMPT})

# ---------- streaming chat ----------
def stream_chat(prompt, continue_partial=False):
    global _interrupted, PARTIAL_REPLY
    
    if continue_partial and PARTIAL_REPLY:
        print(f"[Continuing from interrupted output...]")
        print(f"[Previous output was: {len(PARTIAL_REPLY)} characters]")
    
    url = f"{API_BASE}/chat/completions"
    
    msgs = messages + [{"role": "user", "content": prompt}]
    if continue_partial and PARTIAL_REPLY:
        msgs.append({"role": "assistant", "content": PARTIAL_REPLY + " [INTERRUPTED]"})
    
    payload = {
        "model": MODEL,
        "messages": msgs,
        "stream": True,
        "temperature": 0.1
    }
    full = PARTIAL_REPLY if continue_partial else ""
    PARTIAL_REPLY = ""
    _interrupted = False
    
    key_thread = threading.Thread(target=_key_listener, daemon=True)
    key_thread.start()
    
    try:
        with requests.post(url, json=payload, stream=True, timeout=TIMEOUT) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if _interrupted:
                    print("\n\n[Output interrupted - type 'continue' to resume]")
                    break
                if not line:
                    continue
                if not line.startswith(b"data: "):
                    continue
                data = line[6:]
                if data == b"[DONE]":
                    break
                try:
                    obj = json.loads(data)
                    delta = obj["choices"][0]["delta"]
                    text = delta.get("content")
                    if text:
                        text = text.replace("```", "")
                        text = text.replace("###", "")
                        text = text.replace("**", "")
                        sys.stdout.write(text)
                        sys.stdout.flush()
                        full += text
                except Exception:
                    pass
    except Exception as e:
        print(f"\nError communicating with model: {e}")
    
    print()
    
    if _interrupted:
        PARTIAL_REPLY = full
        save_state()
    else:
        PARTIAL_REPLY = ""
    
    parse_and_execute_output(full)
    save_state()
    
    return full

# ---------- main execution ----------
if __name__ == "__main__":
    # CLI help before starting REPL
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        show_help()
        sys.exit(0)

    print("vLLM Local Coding Agent")
    print("Ctrl+C to exit | Type --help for command list\n")
    
    # Load previous state if available
    if load_state():
        print(f"[Loaded previous state with {len(CURRENT_CONVERSATION)} messages]")
        if PARTIAL_REPLY:
            print(f"[Found interrupted output: {len(PARTIAL_REPLY)} characters]")
            print("[Type 'continue' to resume or continue with new input]")
        print()

    while True:
        user = ""
        try:
            user = input(">>> ").strip()
        except EOFError:
            handler(None, None)

        if not user:
            continue

        readline.add_history(user)

        # ----- commands -----
        if user in ("--help", "-h"):
            show_help()
            continue

        if user == "ls":
            try:
                print("\n".join(os.listdir(".")))
            except Exception as e:
                print(f"Error listing directory: {e}")
            continue

        if user == "tree":
            try:
                print(project_tree())
            except Exception as e:
                print(f"Error building project tree: {e}")
            continue

        if user.startswith("cat "):
            path = user[4:].strip()
            content = read_file(path)
            if content is None:
                print(f"File not found: {path}")
            else:
                print(content)
            continue

        if user.startswith("write "):
            path = user[6:].strip()
            print("Enter content line by line. Type ':wq' on a new line to save.\n")
            lines = []
            try:
                while True:
                    line = input()
                    if line.strip() == ":wq":
                        break
                    lines.append(line)
                content = "\n".join(lines)
                print(write_file(path, content))
            except KeyboardInterrupt:
                print("\nWrite aborted.")
            except Exception as e:
                print(f"Error writing file '{path}': {e}")
            continue

        if user == "test":
            print(run_tests())
            continue

        if user.startswith("pip install "):
            pkg = user[len("pip install "):].strip()
            print(install_package(pkg))
            continue

        if user.startswith("pip uninstall "):
            pkg = user[len("pip uninstall "):].strip()
            print(uninstall_package(pkg))
            continue

        if user.startswith("replace "):
            try:
                _, old, new = user.split(" ", 2)
                print(search_replace(old, new))
            except ValueError:
                print("Usage: replace <old> <new>")
            continue

        if user in ("innit", "/innit"):
            print(generate_agent_md())
            continue

        if user in ("continue", "cont"):
            if not PARTIAL_REPLY:
                print("No interrupted conversation to continue from.")
            else:
                reply = stream_chat("", continue_partial=True)
                CURRENT_CONVERSATION.append({"role": "assistant", "content": reply})
                messages.append({"role": "assistant", "content": reply})
            continue

        if user == "reset":
            messages[:] = [{"role": "system", "content": SYSTEM_PROMPT}]
            CURRENT_CONVERSATION[:] = [{"role": "system", "content": SYSTEM_PROMPT}]
            PARTIAL_REPLY = ""
            save_state()
            print("Conversation reset")
            continue

        # ----- normal chat -----
        messages.append({"role": "user", "content": user})
        CURRENT_CONVERSATION.append({"role": "user", "content": user})
        reply = stream_chat(user)
        messages.append({"role": "assistant", "content": reply})
        CURRENT_CONVERSATION.append({"role": "assistant", "content": reply})
