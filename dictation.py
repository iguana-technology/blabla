"""
Simple dictation app using ElevenLabs Scribe v2 Realtime API.
Records audio from microphone and types transcribed text to the active window.

Usage:
  python dictation.py          # Normal mode (requires API key)
  python dictation.py --mock   # Mock mode (lorem ipsum, no API key needed)
"""

import asyncio
import base64
import ctypes
import json
import os
import sys
import threading

import customtkinter as ctk
import pyaudio
import websockets
from dotenv import load_dotenv
from pynput.keyboard import Controller as KeyboardController, Listener, Key

load_dotenv()

# Mock mode for testing without API key
MOCK_MODE = "--mock" in sys.argv

# Audio settings
SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_SIZE = 1024  # ~64ms chunks at 16kHz
FORMAT = pyaudio.paInt16

# ElevenLabs API
WS_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
API_KEY = os.getenv("ELEVENLABS_API_KEY")

# Lorem ipsum phrases for mock mode
LOREM_PHRASES = [
    "Lorem ipsum dolor sit amet",
    "consectetur adipiscing elit",
    "sed do eiusmod tempor",
    "ut labore et dolore magna",
]


class DictationApp:
    def __init__(self):
        # Setup customtkinter
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.root = ctk.CTk()
        self.root.title("Dictation")
        self.root.geometry("255x60")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.overrideredirect(True)  # Borderless

        # Make corners transparent (Windows)
        self.root.configure(fg_color="#010101")
        self.root.wm_attributes("-transparentcolor", "#010101")

        # Prevent window from stealing focus (Windows)
        self.root.update_idletasks()
        self._set_no_activate()

        self.is_recording = False
        self.audio = pyaudio.PyAudio()
        self.stream = None
        self.ws = None
        self.keyboard = KeyboardController()
        self.loop = None
        self.ws_thread = None
        self.selected_language = ctk.StringVar(value="EN")
        self.full_transcript = ""  # Store all dictated text

        self._setup_ui()
        self._make_draggable()
        self._position_window()
        self._setup_hotkey()

    def _setup_ui(self):
        # Main frame with rounded corners
        main = ctk.CTkFrame(self.root, corner_radius=16, fg_color="#1a1a2e")
        main.pack(fill="both", expand=True, padx=2, pady=2)

        # Inner container
        inner = ctk.CTkFrame(main, corner_radius=0, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=10, pady=8)

        # Circular mic button (left side)
        self.toggle_btn = ctk.CTkButton(
            inner,
            text="🎙",
            command=self._toggle_recording,
            width=44,
            height=44,
            corner_radius=22,  # Fully circular
            font=ctk.CTkFont(size=18),
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
            border_width=2,
            border_color="#3a3a5a",
        )
        self.toggle_btn.pack(side="left", padx=(0, 12))

        # Text labels container (middle, fixed width)
        text_frame = ctk.CTkFrame(inner, fg_color="transparent", width=90)
        text_frame.pack(side="left", fill="y")
        text_frame.pack_propagate(False)

        # Main status text
        self.status_label = ctk.CTkLabel(
            text_frame,
            text="Tap to talk",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#ffffff",
            anchor="w",
        )
        self.status_label.pack(anchor="w")

        # Language dropdown
        self.lang_menu = ctk.CTkOptionMenu(
            text_frame,
            values=["English", "Czech", "German", "Spanish", "French"],
            command=self._on_language_change,
            width=80,
            height=20,
            font=ctk.CTkFont(size=10),
            fg_color="#1a1a2e",
            button_color="#2a2a4a",
            button_hover_color="#3a3a5a",
            dropdown_fg_color="#1a1a2e",
            dropdown_hover_color="#3a3a5a",
            text_color="#666666",
        )
        self.lang_menu.set("English")
        self.lang_menu.pack(anchor="w")

        # Close button (rightmost)
        self.close_btn = ctk.CTkButton(
            inner,
            text="✕",
            command=self._close_app,
            width=28,
            height=28,
            corner_radius=8,
            font=ctk.CTkFont(size=12),
            fg_color="#2a2a4a",
            hover_color="#cc3333",
            text_color="#888888",
        )
        self.close_btn.pack(side="right")

        # Show transcript button (left of close)
        self.show_text_btn = ctk.CTkButton(
            inner,
            text="📝",
            command=self._show_transcript,
            width=28,
            height=28,
            corner_radius=8,
            font=ctk.CTkFont(size=12),
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
            text_color="#888888",
        )
        self.show_text_btn.pack(side="right", padx=(0, 5))

    def _set_no_activate(self):
        """Set window to not steal focus when clicked (Windows only)."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            # WS_EX_NOACTIVATE = 0x08000000
            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE)
        except Exception:
            pass  # Ignore on non-Windows platforms

    def _on_language_change(self, choice):
        """Handle language dropdown change."""
        lang_map = {
            "English": "EN", "Czech": "CS", "German": "DE",
            "Spanish": "ES", "French": "FR"
        }
        self.selected_language.set(lang_map.get(choice, "EN"))

    def _show_transcript(self):
        """Show popup window with full transcript."""
        popup = ctk.CTkToplevel(self.root)
        popup.title("Transcript")
        popup.geometry("400x300")
        popup.attributes("-topmost", True)

        # Center popup relative to main window
        popup.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 400) // 2
        y = self.root.winfo_y() - 320
        popup.geometry(f"+{x}+{y}")

        # Main frame
        frame = ctk.CTkFrame(popup, corner_radius=0, fg_color="#1a1a2e")
        frame.pack(fill="both", expand=True)

        # Text box
        text_box = ctk.CTkTextbox(
            frame,
            font=ctk.CTkFont(size=13),
            fg_color="#2a2a4a",
            text_color="#ffffff",
            wrap="word",
        )
        text_box.pack(fill="both", expand=True, padx=10, pady=10)

        if self.full_transcript:
            text_box.insert("1.0", self.full_transcript)
        else:
            text_box.insert("1.0", "(No text dictated yet)")
            text_box.configure(text_color="#888888")

        # Buttons frame
        btn_frame = ctk.CTkFrame(frame, fg_color="transparent")
        btn_frame.pack(fill="x", padx=10, pady=(0, 10))

        # Copy button
        def copy_text():
            self.root.clipboard_clear()
            self.root.clipboard_append(self.full_transcript)

        copy_btn = ctk.CTkButton(
            btn_frame,
            text="Copy",
            command=copy_text,
            width=80,
            height=28,
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
        )
        copy_btn.pack(side="left")

        # Clear button
        def clear_text():
            self.full_transcript = ""
            text_box.delete("1.0", "end")
            text_box.insert("1.0", "(No text dictated yet)")
            text_box.configure(text_color="#888888")

        clear_btn = ctk.CTkButton(
            btn_frame,
            text="Clear",
            command=clear_text,
            width=80,
            height=28,
            fg_color="#2a2a4a",
            hover_color="#cc3333",
        )
        clear_btn.pack(side="left", padx=(10, 0))

        # Close button
        close_btn = ctk.CTkButton(
            btn_frame,
            text="Close",
            command=popup.destroy,
            width=80,
            height=28,
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
        )
        close_btn.pack(side="right")

    def _setup_hotkey(self):
        """Setup global hotkey (Ctrl+Shift+Space) to toggle recording."""
        self.pressed_keys = set()

        def on_press(key):
            self.pressed_keys.add(key)
            # Check for Ctrl+Shift+Space
            if (
                Key.ctrl_l in self.pressed_keys or Key.ctrl_r in self.pressed_keys
            ) and (
                Key.shift in self.pressed_keys or Key.shift_l in self.pressed_keys or Key.shift_r in self.pressed_keys
            ) and Key.space in self.pressed_keys:
                self.root.after(0, self._toggle_recording)
                self.pressed_keys.clear()

        def on_release(key):
            self.pressed_keys.discard(key)

        self.hotkey_listener = Listener(on_press=on_press, on_release=on_release)
        self.hotkey_listener.daemon = True
        self.hotkey_listener.start()

    def _position_window(self):
        """Position window at bottom center of screen."""
        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        win_w = self.root.winfo_width()
        win_h = self.root.winfo_height()
        x = (screen_w - win_w) // 2
        y = screen_h - win_h - 80
        self.root.geometry(f"+{x}+{y}")

    def _close_app(self):
        if self.is_recording:
            self._stop_recording()
        self.audio.terminate()
        self.root.destroy()

    def _make_draggable(self):
        """Allow dragging the window."""
        self.root.bind("<Button-1>", self._start_drag)
        self.root.bind("<B1-Motion>", self._on_drag)

    def _start_drag(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event):
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _toggle_recording(self):
        if self.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self):
        if not MOCK_MODE and not API_KEY:
            self.status_label.configure(text="No API key!", text_color="#ff6666")
            return

        self.is_recording = True
        self.toggle_btn.configure(
            text="⏹",
            fg_color="#cc3333",
            hover_color="#aa2222",
            border_color="#ff4444"
        )
        self.status_label.configure(text="Listening...", text_color="#66ff66")
        self.lang_menu.configure(state="disabled")

        if MOCK_MODE:
            self.ws_thread = threading.Thread(target=self._run_mock_loop, daemon=True)
        else:
            self.ws_thread = threading.Thread(target=self._run_async_loop, daemon=True)

        self.ws_thread.start()

    def _stop_recording(self):
        self.is_recording = False
        self.toggle_btn.configure(
            text="🎙",
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
            border_color="#3a3a5a"
        )
        self.status_label.configure(text="Tap to talk", text_color="#ffffff")
        self.lang_menu.configure(state="normal")

        if self.stream:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None

        if self.loop and self.ws:
            asyncio.run_coroutine_threadsafe(self._close_ws(), self.loop)

    async def _close_ws(self):
        if self.ws:
            await self.ws.close()
            self.ws = None

    def _run_mock_loop(self):
        """Mock mode: simulate transcription with lorem ipsum."""
        import time

        phrase_index = 0
        while self.is_recording:
            time.sleep(2)
            if not self.is_recording:
                break

            phrase = LOREM_PHRASES[phrase_index % len(LOREM_PHRASES)]
            phrase_index += 1

            words = phrase.split()
            for i in range(len(words)):
                if not self.is_recording:
                    break
                partial = " ".join(words[: i + 1])
                self.root.after(
                    0, lambda p=partial: self.status_label.configure(text=p[-20:], text_color="#66ff66")
                )
                time.sleep(0.1)

            if self.is_recording:
                # Store in full transcript
                self.full_transcript += " " + phrase
                self.root.after(0, lambda t=phrase: self._type_text(t))

    def _run_async_loop(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._stream_audio())
        except Exception as e:
            error_msg = str(e)
            print(f"Error: {error_msg}")
            self.root.after(0, lambda msg=error_msg: self._handle_error(msg))

    def _handle_error(self, msg):
        self.is_recording = False
        self.toggle_btn.configure(
            text="🎙",
            fg_color="#2a2a4a",
            hover_color="#3a3a5a",
            border_color="#3a3a5a"
        )
        self.status_label.configure(text=f"Error: {msg[:15]}", text_color="#ff6666")
        self.lang_menu.configure(state="normal")

    def _get_language_code(self) -> str:
        """Get selected language ISO code."""
        lang_map = {"EN": "en", "CS": "cs", "DE": "de", "ES": "es", "FR": "fr"}
        return lang_map.get(self.selected_language.get(), "en")

    async def _stream_audio(self):
        headers = {"xi-api-key": API_KEY}
        lang_code = self._get_language_code()
        params = f"?model_id=scribe_v2_realtime&language_code={lang_code}"

        try:
            async with websockets.connect(
                WS_URL + params, additional_headers=headers
            ) as ws:
                self.ws = ws

                response = await ws.recv()
                data = json.loads(response)
                if data.get("message_type") != "session_started":
                    raise Exception(f"Unexpected response: {data}")

                self.stream = self.audio.open(
                    format=FORMAT,
                    channels=CHANNELS,
                    rate=SAMPLE_RATE,
                    input=True,
                    frames_per_buffer=CHUNK_SIZE,
                )

                send_task = asyncio.create_task(self._send_audio(ws))
                recv_task = asyncio.create_task(self._receive_text(ws))

                await asyncio.gather(send_task, recv_task)

        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as e:
            raise e

    async def _send_audio(self, ws):
        commit_counter = 0
        while self.is_recording:
            try:
                audio_data = self.stream.read(CHUNK_SIZE, exception_on_overflow=False)
                audio_b64 = base64.b64encode(audio_data).decode("utf-8")

                commit_counter += 1
                should_commit = commit_counter >= 100
                if should_commit:
                    commit_counter = 0

                message = {
                    "message_type": "input_audio_chunk",
                    "audio_base_64": audio_b64,
                    "commit": should_commit,
                }
                await ws.send(json.dumps(message))
                await asyncio.sleep(0.01)

            except Exception as e:
                print(f"Send error: {e}")
                break

    async def _receive_text(self, ws):
        last_typed_text = ""  # Track the actual text we've typed

        while self.is_recording:
            try:
                response = await asyncio.wait_for(ws.recv(), timeout=0.5)
                data = json.loads(response)
                msg_type = data.get("message_type")

                if msg_type == "partial_transcript":
                    partial = data.get("text", "")
                    if partial:
                        # Update status label
                        self.root.after(
                            0, lambda p=partial: self.status_label.configure(text=p[-20:], text_color="#66ff66")
                        )
                        # Prepare text with leading space if needed
                        text_to_type = " " + partial if partial[0] not in ".,!?;:" else partial
                        if text_to_type != last_typed_text:
                            self.root.after(0, lambda new=text_to_type, old=last_typed_text: self._update_text(new, old))
                            last_typed_text = text_to_type

                elif msg_type in ("committed_transcript", "committed_transcript_with_timestamps"):
                    text = data.get("text", "")
                    if text:
                        # Prepare final text
                        final_text = " " + text if text[0] not in ".,!?;:" else text
                        self.root.after(0, lambda new=final_text, old=last_typed_text: self._update_text(new, old, is_final=True))
                        # Store in full transcript
                        self.full_transcript += final_text
                        last_typed_text = ""

            except asyncio.TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                break
            except Exception as e:
                print(f"Receive error: {e}")
                break

    def _update_text(self, new_text, old_text, is_final=False):
        """Update typed text, only changing what differs."""
        # Find common prefix
        common_len = 0
        min_len = min(len(old_text), len(new_text))
        for i in range(min_len):
            if old_text[i] != new_text[i]:
                break
            common_len += 1

        # Delete characters after common prefix
        chars_to_delete = len(old_text) - common_len
        for _ in range(chars_to_delete):
            self.keyboard.tap(Key.backspace)

        # Type new characters after common prefix
        new_suffix = new_text[common_len:]
        if new_suffix:
            self.keyboard.type(new_suffix)

        if is_final:
            self.status_label.configure(text="Listening...", text_color="#66ff66")

    def run(self):
        self.root.mainloop()
        if self.is_recording:
            self._stop_recording()
        self.audio.terminate()


if __name__ == "__main__":
    if MOCK_MODE:
        print("Running in MOCK mode (lorem ipsum)")
    elif not API_KEY:
        print("Error: ELEVENLABS_API_KEY not found in environment")
        print("Create a .env file with: ELEVENLABS_API_KEY=your_key_here")
        print("\nOr run with --mock flag to test without API key:")
        print("  python dictation.py --mock")
        exit(1)

    app = DictationApp()
    app.run()
