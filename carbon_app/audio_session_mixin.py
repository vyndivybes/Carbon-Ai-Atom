from carbon_app.runtime_deps import (get_user_data_dir, Any, Optional, os, undo_stack, audio_devices, EchoGuard, PushToTalk, config_manager, search_memory, core, sensorium, protocols, local_brain, asyncio, threading, json, re, shutil, socket, subprocess, sys, time, traceback, pyperclip, Path, sd, genai, types, CarbonUI, load_memory, update_memory, format_memory_for_prompt, should_extract_memory, extract_memory, auto_learn_interaction, file_processor, flight_finder, open_app, weather_action, send_message, reminder, computer_settings, screen_process, MeetingAssistant, youtube_video, desktop_control, browser_control, file_controller, create_presentation, create_spreadsheet, word_document, create_pdf, connect_list_devices, connect_get_device, connect_get_capabilities, connect_execute, connect_pair_device, connect_disconnect_device, web_search_action, computer_control, game_updater, AttentionMonitor, speak_native, stop_native_speech, handle_call_action, read_event_preview, set_speech_sink, openrouter_client, workspace_store, SmartHomeService, PluginManager, restart_application, update_from_github, get_base_dir, BASE_DIR, API_CONFIG_PATH, PROMPT_PATH, STARTUP_LOG, LIVE_MODEL, CHANNELS, SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE, CHUNK_SIZE, LIVE_CONNECT_TIMEOUT, _SINGLE_INSTANCE_MUTEX, _get_api_key, _is_port_in_use, _startup_log, _ensure_desktop_shortcut)
from carbon_app.routing_helpers import (_load_system_prompt, _extract_gemini_text, _gemini_text_reply, _ig_gemini_reply, _clipboard_gemini_reply, _looks_like_code_request, _looks_like_website_request, _looks_like_presentation_request, _looks_like_spreadsheet_request, _extract_skill_creation_goal, _is_gemini_limit_error, _looks_like_camera_request, _looks_like_screen_request, _looks_like_daily_briefing_request, _wakeword_detected, _build_task_plan, _last_memory_input, _update_memory_async, _memory_context_for_request)
from carbon_app.tool_declarations import TOOL_DECLARATIONS

class CarbonAudioSessionMixin:
    def set_speaking(self, value: bool):
        with self._speaking_lock:
            if self._is_speaking == value:
                return
            self._is_speaking = value
            now = time.monotonic()
            if value:
                self._spoke_start_time = now
            else:
                self._last_spoke_time = now
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def trigger_barge_in(self):
        """Immediately interrupts AI speech playback and switches state to LISTENING."""
        with self._speaking_lock:
            if not self._is_speaking and not getattr(self, "_server_turn_active", False):
                return
            self._is_speaking = False
            self._server_turn_active = False
            self._discard_server_audio = True
            self._last_spoke_time = time.monotonic()

        try:
            from actions.attention_monitor import stop_native_speech
            stop_native_speech()
        except Exception:
            pass

        try:
            if self.audio_in_queue:
                while not self.audio_in_queue.empty():
                    try:
                        self.audio_in_queue.get_nowait()
                    except Exception:
                        break
        except Exception:
            pass

        try:
            from core.live_voice_engine import LiveVoiceEngine
            LiveVoiceEngine.get_instance().trigger_interruption(source="pc_barge_in")
        except Exception:
            pass

        try:
            from sound_manager import SoundManager
            SoundManager.instance().play_listening_start()
        except Exception:
            pass

        if hasattr(self, "ui") and self.ui and not self.ui.muted:
            self.ui.set_state("LISTENING")

    def speak(self, text: str, proactive: bool = True):
        text = (text or "").strip()
        if not text:
            return

        if hasattr(self.ui, "set_live_subtitles"):
            self.ui.set_live_subtitles("CARBON", text, interim=False)

        if getattr(self, "_in_live_tool", False):
            # Gemini Live duplex tool execution will vocalize completion via send_tool_response
            return

        if self.session and self._loop:
            # Route text through Gemini Live API for the unified native Charon voice
            import asyncio
            async def _send():
                try:
                    prompt = (
                        f"Deliver this update aloud to the user right now in your Charon voice. "
                        f"Speak directly to the user as Carbon Atom without saying thank you or acknowledging this prompt:\n{text}"
                    )
                    content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
                    await self.session.send_client_content(turns=[content], turn_complete=True)
                except Exception as e:
                    print(f"[CARBON ATOM] Charon speech send err: {e}")
                    def _fallback():
                        try:
                            self.set_speaking(True)
                            from actions.attention_monitor import _speak_edge_native
                            _speak_edge_native(text)
                        except Exception as exc:
                            print(f"[Carbon Speak] Fallback speech failed: {exc}")
                        finally:
                            self.set_speaking(False)
                    threading.Thread(target=_fallback, daemon=True).start()
            asyncio.run_coroutine_threadsafe(_send(), self._loop)
        else:
            def _speak_thread():
                try:
                    self.set_speaking(True)
                    from actions.attention_monitor import _speak_edge_native
                    _speak_edge_native(text)
                except Exception as exc:
                    print(f"[Carbon Speak] Offline speech failed: {exc}")
                finally:
                    self.set_speaking(False)
            threading.Thread(target=_speak_thread, daemon=True, name="carbon-offline-speak").start()

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    async def _serve_dashboard(self):
        if self._dashboard is None:
            self.ui.write_log("ERR: Mobile Connect disabled because dashboard dependencies are missing.")
            return
        try:
            self._dashboard.set_connect_callback(self._on_phone_connected)
            self._dashboard.set_wake_callback(lambda: None)
            await self._dashboard.serve()
        except Exception as e:
            self.ui.write_log(f"ERR: Mobile Connect server failed: {e}")
            traceback.print_exc()

    async def _consume_remote_commands(self):
        if self._dashboard is None:
            return
        while True:
            text = await self._dashboard._command_queue.get()
            if text:
                try:
                    self.ui.submit_external_command(text, source="mobile")
                except Exception:
                    self._on_text_command(text, source="mobile")

    async def _relay_phone_audio(self):
        if self._dashboard is None:
            return
        while True:
            frame = await self._dashboard._phone_audio_queue.get()
            if not self.out_queue:
                continue
            self._phone_active = True
            try:
                await self.out_queue.put(frame)
            finally:
                await asyncio.sleep(0.08)
                if self._dashboard._phone_audio_queue.empty():
                    self._phone_active = False

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            try:
                await self.session.send_realtime_input(media=msg)
            except Exception:
                pass

    async def _listen_audio(self):
        print("[CARBON ATOM] 🎤 Mic started")
        loop = asyncio.get_event_loop()
        import numpy as np

        _mic_name = config_manager.get_input_device()
        _mic_dev = audio_devices.resolve(_mic_name, "input") if _mic_name else None
        available_inputs = audio_devices.list_devices("input")
        if _mic_dev is None and available_inputs:
            _mic_name = available_inputs[0]
            _mic_dev = audio_devices.resolve(_mic_name, "input")
        if _mic_dev is None:
            self.ui.write_log(
                "SYS: No usable microphone is available at the configured sample rate. "
                "Voice input is paused; text and mobile remote remain available."
            )
            while True:
                await asyncio.sleep(60)

        speech_buffer = bytearray()
        silence_chunks = 0
        _last_ui_lvl = 0.0
        _last_lvl_time = 0.0

        def callback(indata, frames, time_info, status):
            nonlocal silence_chunks
            with self._speaking_lock:
                carbon_speaking = self._is_speaking
            if self._phone_active:
                return

            if getattr(self, "_ptt_enabled", False) and not getattr(self, "_ptt_held", False):
                data = np.zeros_like(indata).tobytes()
                loop.call_soon_threadsafe(
                    self.out_queue.put_nowait,
                    {"data": data, "mime_type": "audio/pcm"}
                )
                return
            
            if not self.ui.muted or getattr(self.ui, "_wakeword_listening", False):
                lvl = float(np.sqrt(np.mean(np.square(indata, dtype=np.float32))))
                
                now = time.monotonic()
                last_spoke = getattr(self, "_last_spoke_time", 0.0)
                in_echo_tail = (now - last_spoke) < 0.35  # 350ms echo tail post-speech

                # 1. Update UI visualizer at smooth throttled rate (< 30fps)
                if not self.ui.muted:
                    nonlocal _last_ui_lvl, _last_lvl_time
                    if (now - _last_lvl_time) > 0.033:
                        _last_lvl_time = now
                        norm_v = min(1.0, lvl / 1200.0)
                        if abs(norm_v - _last_ui_lvl) > 0.01:
                            _last_ui_lvl = norm_v
                            try:
                                self.ui.set_audio_level(norm_v)
                            except Exception:
                                pass

                # 2. If Carbon is actively speaking: check ONLY for deliberate user barge-in!
                if carbon_speaking:
                    norm_lvl = lvl / 32767.0
                    user_speaking = False
                    # Allow a 250ms onset grace period so initial speaker transients do not false-trigger
                    speech_duration = now - getattr(self, "_spoke_start_time", 0.0)
                    if speech_duration > 0.25:
                        try:
                            user_speaking = self._echo.is_user_speech(indata, SEND_SAMPLE_RATE, norm_lvl)
                        except Exception:
                            pass
                    # Interrupt only if EchoGuard positively identifies sustained user speech formants
                    if user_speaking and lvl > 350.0:
                        loop.call_soon_threadsafe(self.trigger_barge_in)
                    # Never stream speaker audio back to Gemini Live
                    return

                # 3. If in post-speech echo tail (room reverberation): discard frame
                if in_echo_tail:
                    return

                # 4. Feed PCM to LiveVoiceEngine for Web/Mobile clients
                try:
                    from core.live_voice_engine import LiveVoiceEngine
                    LiveVoiceEngine.get_instance().feed_pcm_audio(indata.tobytes(), source="pc_mic")
                except Exception:
                    pass

                # 5. When silent and unmuted: stream clean microphone audio to Gemini Live duplex
                if not self.ui.muted:
                    loop.call_soon_threadsafe(
                        self.out_queue.put_nowait,
                        {"data": indata.tobytes(), "mime_type": "audio/pcm"}
                    )

        try:
            with sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                device=_mic_dev,
                callback=callback,
            ):
                print(f"[CARBON ATOM] 🎤 Mic stream open ({_mic_name or 'Default'})")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[CARBON ATOM] ❌ Mic: {e}")
            raise

    async def _receive_audio(self):
        print("[CARBON ATOM] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            self._resume_handle = _sru.new_handle

                    if response.data:
                        if getattr(self, "_discard_server_audio", False):
                            # Turn was interrupted; discard residual audio chunks
                            continue
                        self._server_turn_active = True
                        if not self._is_speaking:
                            self.set_speaking(True)
                        self.audio_in_queue.put_nowait(response.data)

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = sc.output_transcription.text
                            if txt:
                                out_buf.append(txt)
                                if hasattr(self.ui, "set_live_subtitles"):
                                    self.ui.set_live_subtitles("CARBON", "".join(out_buf).strip(), interim=True)
                        elif getattr(sc, "model_turn", None):
                            for part in sc.model_turn.parts:
                                if getattr(part, "text", None) and not getattr(part, "thought", False):
                                    txt = part.text
                                    if txt and txt not in out_buf:
                                        out_buf.append(txt)
                                        if hasattr(self.ui, "set_live_subtitles"):
                                            self.ui.set_live_subtitles("CARBON", "".join(out_buf).strip(), interim=True)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = sc.input_transcription.text.strip()
                            if txt:
                                try:
                                    from actions.attention_monitor import stop_native_speech
                                    stop_native_speech()
                                except Exception:
                                    pass
                                in_buf.append(txt)
                                if hasattr(self.ui, "set_live_subtitles"):
                                    self.ui.set_live_subtitles("YOU", " ".join(in_buf), interim=True)
                                if self.ui.muted and _wakeword_detected(txt):
                                    try:
                                        self.ui.set_muted_state(False, wakeword=True)
                                        self.ui.write_log("SYS: Wake word detected. Mic active.")
                                    except Exception:
                                        pass

                        if sc.turn_complete:
                            self._server_turn_active = False
                            self._discard_server_audio = False
                            full_in = "".join(in_buf).strip()
                            if full_in:
                                self.ui.write_log(f"You: {full_in}")
                                if hasattr(self.ui, "set_live_subtitles"):
                                    self.ui.set_live_subtitles("YOU", full_in, interim=False)
                            in_buf = []

                            full_out = "".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"Carbon Atom: {full_out}")
                                if hasattr(self.ui, "set_live_subtitles"):
                                    self.ui.set_live_subtitles("CARBON", full_out, interim=False)
                                try:
                                    self.ui.finish_task_workspace(full_out, "Reply delivered.", 100)
                                except Exception:
                                    pass
                            out_buf = []

                            if full_in and len(full_in) > 5:
                                threading.Thread(
                                    target=_update_memory_async,
                                    args=(full_in, full_out),
                                    daemon=True
                                ).start()

                    if response.tool_call:
                        self.ui.set_state("EXECUTING")
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            print(f"[CARBON ATOM] 📞 {fc.name}")
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        self.ui.set_state("THINKING")
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )

        except Exception as e:
            print(f"[CARBON ATOM] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    async def _play_audio(self):
        print("[CARBON ATOM] 🔊 Play started")
        loop = asyncio.get_event_loop()
        import numpy as np

        _spk_name = config_manager.get_output_device()
        _spk_dev = audio_devices.resolve(_spk_name, "output") if _spk_name else None

        stream = sd.RawOutputStream(
            samplerate=RECEIVE_SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=0,
            device=_spk_dev,
        )
        stream.start()
        try:
            while True:
                try:
                    if self._is_speaking:
                        # Wait up to 0.45s between audio chunks before concluding speech
                        chunk = await asyncio.wait_for(self.audio_in_queue.get(), timeout=0.45)
                    else:
                        chunk = await self.audio_in_queue.get()
                except asyncio.TimeoutError:
                    if self._is_speaking and self.audio_in_queue.empty():
                        self.set_speaking(False)
                    continue

                if getattr(self, "_discard_server_audio", False):
                    continue

                if not self._is_speaking:
                    self.set_speaking(True)

                try:
                    pcm = np.frombuffer(chunk, dtype=np.int16)
                    lvl = float(np.sqrt(np.mean(np.square(pcm, dtype=np.float32))))
                    self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, lvl)
                    self.ui.set_audio_level(min(1.0, lvl / 2500.0))
                    # Relay output audio chunk to any connected browser/mobile live voice clients
                    from core.live_voice_engine import LiveVoiceEngine
                    LiveVoiceEngine.get_instance().broadcast_audio_chunk(chunk)
                except Exception:
                    pass
                await asyncio.to_thread(stream.write, chunk)
        except Exception as e:
            print(f"[CARBON ATOM] ❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    async def run(self):
        # announce boot steps to UI overlay (thread-safe wrappers)
        try:
            self.ui.boot_add_step("Load configuration")
            self.ui.boot_add_step("Start attention monitor")
            self.ui.boot_add_step("Start dashboard server")
            self.ui.boot_add_step("Initialize audio")
            self.ui.boot_add_step("Connect AI backend")
            self.ui.boot_add_step("Finalize startup")
            self.ui.boot_set_progress(3, "Preparing startup...")
        except Exception:
            pass

        self._attention_monitor.start()
        try:
            self.ui.boot_set_step_status("Start attention monitor", "done")
            self.ui.boot_set_progress(12, "Attention monitor online")
        except Exception:
            pass
        if self._dashboard is not None:
            if not self._dashboard_started:
                self._dashboard_started = True
                asyncio.create_task(self._serve_dashboard())
                try:
                    self.ui.boot_set_step_status("Start dashboard server", "done")
                    self.ui.boot_set_progress(22, "Mobile connect server running")
                except Exception:
                    pass
            asyncio.create_task(self._consume_remote_commands())
            asyncio.create_task(self._relay_phone_audio())
        try:
            self.ui.boot_set_progress(36, "Initializing AI client")
        except Exception:
            pass

        client = genai.Client(
            api_key=_get_api_key(),
            http_options={"api_version": "v1beta"}
        )

        while True:
            try:
                print("[CARBON ATOM] 🔌 Connecting...")
                self.ui.set_state("THINKING")
                config = self._build_config()

                connect_cm = client.aio.live.connect(model=LIVE_MODEL, config=config)
                session = await asyncio.wait_for(connect_cm.__aenter__(), timeout=LIVE_CONNECT_TIMEOUT)
                try:
                    async with asyncio.TaskGroup() as tg:
                        self.session        = session
                        self._loop          = asyncio.get_event_loop()
                        self.audio_in_queue = asyncio.Queue()
                        self.out_queue      = asyncio.Queue()  # Fix: removed maxsize=10 to prevent dropping packets
                        
                        print("[CARBON ATOM] ✅ Connected.")
                        try:
                            self.ui.boot_set_step_status("Connect AI backend", "done")
                            self.ui.boot_set_progress(75, "AI backend connected")
                        except Exception:
                            pass
                        self.ui.set_state("LISTENING")
                        self.ui.write_log("SYS: Carbon Atom online.")

                        tg.create_task(self._send_realtime())
                        tg.create_task(self._listen_audio())
                        tg.create_task(self._relay_phone_audio())
                        tg.create_task(self._receive_audio())
                        tg.create_task(self._play_audio())
                        if not self._startup_briefing_started:
                            self._startup_briefing_started = True
                            threading.Thread(
                                target=_speak_daily_briefing,
                                args=(self.ui, self.speak),
                                daemon=True,
                                name="daily-briefing",
                            ).start()
                        try:
                            self.ui.boot_set_step_status("Initialize audio", "done")
                            self.ui.boot_set_progress(92, "Audio subsystems online")
                        except Exception:
                            pass
                        # finalize
                        try:
                            self.ui.boot_set_step_status("Finalize startup", "done")
                            self.ui.boot_set_progress(100, "Startup complete")
                        except Exception:
                            pass
                finally:
                    try:
                        await connect_cm.__aexit__(None, None, None)
                    except Exception:
                        pass
                    
            except Exception as e:
                print(f"[CARBON ATOM] ⚠️ {e}")
                traceback.print_exc()
                if _is_gemini_limit_error(e):
                    self._use_openrouter_first = True
                self.session = None
                self._loop = None
            self.set_speaking(False)
            self.ui.set_state("LISTENING")
            print("[CARBON ATOM] 🔄 Reconnecting in 5s...")
            await asyncio.sleep(5)
