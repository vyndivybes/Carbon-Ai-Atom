from carbon_app.runtime_deps import (DashboardServer, get_carbon_connect_service, set_ig_prompt_callback, start_ig_daemon)
from carbon_app.runtime_deps import (get_user_data_dir, Any, Optional, os, undo_stack, audio_devices, EchoGuard, PushToTalk, config_manager, search_memory, core, sensorium, protocols, local_brain, asyncio, threading, json, re, shutil, socket, subprocess, sys, time, traceback, pyperclip, Path, sd, genai, types, CarbonUI, load_memory, update_memory, format_memory_for_prompt, should_extract_memory, extract_memory, auto_learn_interaction, file_processor, flight_finder, open_app, weather_action, send_message, reminder, computer_settings, screen_process, MeetingAssistant, youtube_video, desktop_control, browser_control, file_controller, create_presentation, create_spreadsheet, word_document, create_pdf, connect_list_devices, connect_get_device, connect_get_capabilities, connect_execute, connect_pair_device, connect_disconnect_device, web_search_action, computer_control, game_updater, AttentionMonitor, speak_native, stop_native_speech, handle_call_action, read_event_preview, set_speech_sink, openrouter_client, workspace_store, SmartHomeService, PluginManager, restart_application, update_from_github, get_base_dir, BASE_DIR, API_CONFIG_PATH, PROMPT_PATH, STARTUP_LOG, LIVE_MODEL, CHANNELS, SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE, CHUNK_SIZE, LIVE_CONNECT_TIMEOUT, _SINGLE_INSTANCE_MUTEX, _get_api_key, _is_port_in_use, _startup_log, _ensure_desktop_shortcut)
from carbon_app.routing_helpers import (_load_system_prompt, _extract_gemini_text, _gemini_text_reply, _ig_gemini_reply, _clipboard_gemini_reply, _looks_like_code_request, _looks_like_website_request, _looks_like_presentation_request, _looks_like_spreadsheet_request, _extract_skill_creation_goal, _is_gemini_limit_error, _looks_like_camera_request, _looks_like_screen_request, _looks_like_daily_briefing_request, _wakeword_detected, _build_task_plan, _last_memory_input, _update_memory_async, _memory_context_for_request)
from carbon_app.tool_declarations import TOOL_DECLARATIONS

from carbon_app.messaging_mixin import CarbonMessagingMixin
from carbon_app.tool_executor_mixin import CarbonToolExecutorMixin
from carbon_app.audio_session_mixin import CarbonAudioSessionMixin

def _speak_daily_briefing(ui=None, speak=None) -> None:
    try:
        from actions.daily_briefing import compile_unified_briefing
        data, narrative = compile_unified_briefing()
        if ui:
            ui.show_daily_briefing(data)
            ui.write_log(f"Carbon Atom: {narrative}")
        (speak or speak_native)(narrative)
    except Exception as e:
        print(f"[DailyBriefing] Error: {e}")
    


class CarbonLive(CarbonMessagingMixin, CarbonToolExecutorMixin, CarbonAudioSessionMixin):
    def __init__(self, ui: CarbonUI, dashboard=None, dashboard_started: bool = False, enable_dashboard: bool = True):
        self.ui             = ui
        self._smart_home    = SmartHomeService()
        self.session        = None
        self.audio_in_queue = None
        self.out_queue      = None
        self._startup_briefing_started = False
        self._loop          = None
        self._is_speaking   = False
        self._server_turn_active = False
        self._discard_server_audio = False
        self._spoke_start_time = 0.0
        self._last_spoke_time = 0.0
        self._speaking_lock = threading.Lock()
        self._use_openrouter_first = False
        self._pending_attention: dict | None = None
        self._pending_reply_event: dict | None = None
        self._reply_mode = False
        self._attention_lock = threading.Lock()
        self._attention_monitor = AttentionMonitor(on_event=self._on_external_notification)
        try:
            set_speech_sink(self.speak)
        except Exception:
            pass
            
        try:
            from actions.background_monitor import set_monitor_speech_sink
            set_monitor_speech_sink(self.speak)
        except Exception as e:
            print(f"[Main] Failed to init background monitor: {e}")
        self._meeting_lock = threading.Lock()
        self._meeting_active = False
        self._meeting_event: dict | None = None
        self._meeting_assistant = MeetingAssistant(
            on_update=self._on_meeting_update,
            on_state=self._on_meeting_state,
        )
        self._phone_active = False
        self._dashboard = dashboard if dashboard is not None else (DashboardServer() if (enable_dashboard and DashboardServer is not None) else None)
        self._dashboard_started = bool(dashboard_started and self._dashboard is not None)
        self.ui.on_text_command = self._on_text_command
        self.ui.on_attention_action = self._on_attention_action
        self.ui.on_remote_clicked = self._make_remote_key
        self._echo = EchoGuard()
        self._resume_handle = None
        self._ptt = None
        self._ptt_held = False
        try:
            self._ptt_enabled = config_manager.get_push_to_talk_enabled()
            if self._ptt_enabled:
                self.set_push_to_talk(True)
        except Exception:
            self._ptt_enabled = False

        try:
            audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)
            audio_devices.prefetch()
        except Exception:
            pass
        self._last_activity = time.monotonic()
        self._idle_prompts = [
            "Hey, you there?",
            "Yo, get alive.",
            "How may I help, bro?",
            "Need anything?",
            "I'm here if you want me.",
        ]
        try:
            from core.live_voice_engine import LiveVoiceEngine
            _lve = LiveVoiceEngine.get_instance()
            _lve.on_user_transcript = lambda txt, interim: self.ui.set_live_subtitles("YOU", txt, interim)
            _lve.on_ai_transcript = lambda txt, interim: self.ui.set_live_subtitles("CARBON", txt, interim)
        except Exception:
            pass

        self._idle_speech_thread = threading.Thread(target=self._idle_speech_loop, daemon=True)
        self._idle_speech_thread.start()

    def set_push_to_talk(self, enabled: bool) -> str:
        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"
        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        try:
            self.ui.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global" else " (works while window focused).")
            )
        except Exception:
            pass
        return scope

    def _on_ptt(self, held: bool) -> None:
        self._ptt_held = held

    def _reset_idle_activity(self):
        self._last_activity = time.monotonic()

    def _should_announce_idle(self) -> bool:
        if self.ui.muted:
            return False
        if self._is_speaking:
            return False
        if self._meeting_active:
            return False
        if self._pending_attention:
            return False
        if time.monotonic() - self._last_activity < 240:
            return False
        return True

    def _idle_speech_loop(self):
        try:
            from actions.proactive import ProactiveEngine
            engine = ProactiveEngine(min_silence_secs=300, check_cooldown=600)  # Shorter defaults for testing
        except ImportError:
            engine = None

        while True:
            time.sleep(60.0)
            if not engine:
                continue
            
            try:
                if self.ui.muted or self._is_speaking or self._meeting_active or self._pending_attention:
                    continue
                
                # Check if it should trigger using the engine's time monotonic logic
                if engine.should_trigger(self._last_activity):
                    engine.mark_triggered()
                    prompt = engine.build_prompt(memory={})
                    
                    if self.session and self._loop:
                        import asyncio
                        async def _send():
                            try:
                                content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
                                await self.session.send_client_content(turns=[content], turn_complete=True)
                            except Exception as e:
                                print(f"[Proactive] Error: {e}")
                        asyncio.run_coroutine_threadsafe(_send(), self._loop)
                        self._reset_idle_activity()
                    
            except Exception as e:
                print(f"[Proactive] Error: {e}")

    def _make_remote_key(self):
        if self._dashboard is None:
            self.ui.write_log("ERR: Mobile Connect unavailable. Install fastapi, uvicorn, cryptography, and qrcode[pil].")
            return None
        key = self._dashboard.new_key()
        url = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _on_phone_connected(self):
        try:
            self.ui.notify_phone_connected()
        except Exception:
            pass

    def _on_text_command(self, text: str, source: str = "local"):
        self._reset_idle_activity()
        text = (text or "").strip()
        if not text:
            return
        if len(text) > 4:
            threading.Thread(
                target=_update_memory_async,
                args=(text, ""),
                daemon=True
            ).start()
        self.ui.set_state("THINKING")
        try:
            stop_native_speech()
        except Exception:
            pass

        # Fast emergency stop check for active StudyGuard session
        lower_fast = text.lower().strip()
        study_stop_words = {
            "stop", "stop it", "cancel", "halt", "end", "quit", "abort",
            "stop study", "stop studying", "cancel study", "end study", "quit study",
            "stop session", "end session", "cancel session", "stop study session", "end study session"
        }
        if lower_fast in study_stop_words or any(lower_fast.startswith(p + " ") for p in ("stop study", "end study", "cancel study", "stop session")):
            try:
                from core.study_guard import get_study_guard_manager
                sg = get_study_guard_manager()
                if sg.is_active:
                    res = sg.stop_session()
                    stats = res.get("stats", {})
                    card_path = res.get("card_path")
                    summary = res.get("summary", "")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Session Stopped", output=summary, percent=100)
                    if hasattr(self.ui, "show_hud_deliverable"):
                        self.ui.show_hud_deliverable(
                            title=f"Study: {stats.get('subject', 'Sprint')}",
                            summary=f"Focus Efficiency: {stats.get('focus_score')}%\nTotal Time: {int(stats.get('total_seconds', 0) // 60)}m",
                            bullets=[
                                f"Focus Score: {stats.get('focus_score')}%",
                                f"Focus Time: {int(stats.get('active_focus_seconds', 0) // 60)} minutes",
                                f"Sleep Alerts: {stats.get('sleep_alerts', 0)}",
                                f"Phone Distractions: {stats.get('phone_alerts', 0)}",
                            ],
                            file_path=card_path,
                            kind="study_guard"
                        )
                    self.speak("Study session stopped, sir.")
                    return
            except Exception as e_sg_stop:
                self.ui.write_log(f"ERR: StudyGuard stop failed: {e_sg_stop}")

        # allow plugins to handle the incoming text command first
        try:
            pm = getattr(self, "plugin_manager", None)
            if pm is not None:
                handled = pm.dispatch("on_text_command", text, source)
                if handled:
                    return
        except Exception:
            pass
        if self._reply_mode:
            if self._handle_pending_reply(text):
                return
            # Still in reply mode but no pending reply event means reset and continue
            self._reply_mode = False

        if getattr(self, "_ig_reply_mode", False):
            if self._handle_ig_reply_flow(text):
                return

        if getattr(self, "_email_mode", False):
            if self._handle_email_flow(text):
                return

        # Direct verbal toggle for Air-Gapped Offline Mode
        lower = text.lower().strip()
        if any(p in lower for p in ("switch to offline mode", "go offline", "turn on offline mode", "enable offline mode", "air gap mode")):
            config_manager.set_setting("offline_mode_enabled", True)
            config_manager.set_setting("default_ai_provider", "Local")
            self.ui.write_log("🔒 SYSTEM: Air-Gapped Offline Mode ENGAGED. All operations running 100% locally.")
            self.speak("Offline mode engaged, sir. Running 100 percent locally on your machine.", proactive=True)
            return

        if any(p in lower for p in ("switch to online mode", "go online", "turn off offline mode", "disable offline mode")):
            config_manager.set_setting("offline_mode_enabled", False)
            config_manager.set_setting("default_ai_provider", "Google Gemini")
            self.ui.write_log("🌐 SYSTEM: Offline Mode DISENGAGED. Cloud connectivity restored.")
            self.speak("Online mode restored, sir. Cloud connectivity is active.", proactive=True)
            return

        # Check for email command initiation
        lower = text.lower()
        skill_goal = _extract_skill_creation_goal(text)
        if skill_goal is not None:
            if not skill_goal:
                prompt = "What should the new skill or feature do?"
                self.ui.write_log(f"Carbon Atom: {prompt}")
                self.speak(prompt)
                return

            try:
                self.ui.begin_task_workspace(
                    text,
                    ["Generate the requested feature", "Validate it in the skill sandbox", "Register it for future use"],
                    source=source or "local",
                )
            except Exception:
                pass

            self.speak("Starting feature creation now.")
            threading.Thread(
                target=self._forge_skill,
                args=(skill_goal,),
                daemon=True,
                name="skill-forge",
            ).start()
            return

        if lower.startswith("email ") or lower.startswith("mail ") or "send email" in lower or "write email" in lower or "compose email" in lower:
            # Extract recipient
            rem = text
            for prefix in ("send email", "send an email", "write email", "write an email", "compose email", "compose an email", "email", "mail"):
                if rem.lower().strip().startswith(prefix):
                    rem = rem.strip()[len(prefix):].strip()
                    break
            
            # Remove leading "to " if present
            if rem.lower().startswith("to "):
                rem = rem[3:].strip()
                
            recipient = rem.strip()
            self._email_mode = True
            self._email_recipient = recipient
            
            try:
                self.ui.begin_task_workspace(
                    text,
                    [
                        "Identify the recipient",
                        "Select email application",
                        "Collect message content",
                        "Open application & compose",
                    ],
                    source=source or "local",
                )
            except Exception:
                pass
                
            if not recipient:
                self._email_step = 0
                prompt = "Who would you like to send the email to?"
                self.ui.write_log(f"Carbon Atom: {prompt}")
                self.speak(prompt)
                try:
                    self.ui.update_task_workspace(
                        status="Identifying recipient",
                        output="Asking for email recipient...",
                        percent=10,
                    )
                except Exception:
                    pass
            else:
                self._email_step = 1
                prompt = "Which email app would you like to use? (Gmail, default mail app, etc.)"
                self.ui.write_log(f"Carbon Atom: {prompt}")
                self.speak(prompt)
                try:
                    self.ui.update_task_workspace(
                        status="Selecting email app",
                        output=f"Recipient identified: {recipient}. Asking for email application...",
                        percent=25,
                    )
                except Exception:
                    pass
            return

        if _looks_like_daily_briefing_request(text):
            try:
                self.ui.begin_task_workspace(
                    text,
                    ["Collecting weather, schedule, inbox, and headlines", "Delivering your briefing"],
                    source=source or "local",
                )
            except Exception:
                pass
            self.speak("Preparing your daily briefing.")

            def _run_daily_briefing():
                try:
                    from actions.daily_briefing import daily_briefing
                    daily_briefing(parameters={"category": "all"}, player=self.ui, speak=self.speak)
                except Exception as exc:
                    message = f"Daily briefing failed: {exc}"
                    try:
                        self.ui.write_log(f"ERR: {message}")
                    except Exception:
                        pass
                    self.speak(message)

            threading.Thread(
                target=_run_daily_briefing,
                daemon=True,
                name="daily-briefing",
            ).start()
            return

        try:
            from smart_home.smart_device_manager import SmartDeviceManager
            sd_mgr = SmartDeviceManager()
            devices = self._smart_home.list_devices()
            routed_text_home = sd_mgr.route_command(text, devices)
            if routed_text_home != text:
                print(f"[CARBON ATOM] Redirection: '{text}' -> '{routed_text_home}'")
                text = routed_text_home
        except Exception as e:
            print(f"[CARBON ATOM] Redirection error: {e}")

        # =========================================================================
        # 3-TIER INTELLIGENT INTENT DISPATCHER
        # Tier 1: Instant Local Reflex (< 2ms)
        # Tier 2: Learned Phrase Cache (< 1ms)
        # Tier 3: Fast Semantic AI (~200ms)
        # =========================================================================
        try:
            from core.intent_dispatcher import get_intent_dispatcher
            dispatcher = get_intent_dispatcher()

            connected_devices = []
            try:
                from actions.carbon_connect import connect_list_devices
                dev_res = json.loads(connect_list_devices(parameters={}, player=self.ui))
                connected_devices = dev_res.get("devices", [])
            except Exception:
                connected_devices = []

            active_win = ""
            try:
                if hasattr(self.ui, "get_active_window_title"):
                    active_win = self.ui.get_active_window_title()
            except Exception:
                pass

            # If Gemini Live duplex session is active, bypass slow Tier 3 REST classification for 0ms local reflex
            live_active = bool(self.session and self._loop and getattr(self, "_loop", None).is_running())
            intent_res = dispatcher.resolve(
                text,
                connected_devices=connected_devices,
                active_window=active_win,
                enable_ai_tier=(source != "instagram" and not live_active)
            )

            if intent_res.intent == "media_control":
                def _run_media_control():
                    try:
                        from actions.media_keys import volume_up, volume_down, volume_mute, volume_set, media_play_pause, media_next, media_previous
                    except Exception:
                        pass
                    if intent_res.action == "volume_up":
                        volume_up()
                    elif intent_res.action == "volume_down":
                        volume_down()
                    elif intent_res.action == "volume_mute":
                        volume_mute()
                    elif intent_res.action == "volume_set":
                        val = int(intent_res.parameters.get("value", 50))
                        volume_set(val)
                    elif intent_res.action in {"media_pause", "media_play"}:
                        media_play_pause()
                    elif intent_res.action == "media_next":
                        media_next()
                    elif intent_res.action == "media_previous":
                        media_previous()
                    if intent_res.voice_ack:
                        self.speak(intent_res.voice_ack)
                threading.Thread(target=_run_media_control, daemon=True).start()
                return

            if intent_res.intent == "meeting_mode":
                if intent_res.action == "start":
                    self._start_meeting_mode("Meeting mode activated.")
                else:
                    self._stop_meeting_mode("Meeting mode closed.")
                return

            if intent_res.intent == "open_app":
                from actions.open_app import open_app
                app_name = intent_res.parameters.get("app_name", "")
                if app_name:
                    def _run_open_local():
                        open_app({"app_name": app_name}, player=self.ui)
                        self.speak(intent_res.voice_ack or f"Opening {app_name}, sir.")
                    threading.Thread(target=_run_open_local, daemon=True).start()
                    return

            if intent_res.intent == "mobile_connect" and source != "instagram":
                if self._handle_carbon_connect_command(text, source=source or "local", parsed_intent=intent_res):
                    return

            if intent_res.intent == "vision":
                vision_angle = intent_res.parameters.get("angle", "camera" if "cam" in intent_res.action else "screen")
                workspace_title = "Webcam Inspection" if vision_angle == "camera" else "Screen Analysis"
                status_text = "Checking camera..." if vision_angle == "camera" else "Scanning screen..."
                output_text = "Carbon Atom is inspecting your camera..." if vision_angle == "camera" else "Carbon Atom is inspecting your screen..."
                
                try:
                    self.ui.update_task_workspace(
                        title=workspace_title,
                        command=text,
                        plan=["Capture visual frame", "Analyze with vision AI", "Report observations"],
                        status=status_text,
                        output=output_text,
                        percent=40,
                        source=source or "local",
                    )
                except Exception:
                    pass

                img_bytes = None
                if vision_angle == "screen" and hasattr(self.ui, "capture_screen_bytes"):
                    img_bytes = self.ui.capture_screen_bytes()

                def _run_vision_process():
                    success = screen_process(
                        parameters={"angle": vision_angle, "text": text},
                        response=None,
                        player=self.ui,
                        session_memory=None,
                        image_bytes=img_bytes,
                    )
                    if not success:
                        try:
                            self.ui.update_task_workspace(
                                status=f"{workspace_title} failed",
                                output="Visual perception could not complete. Check your camera or screen permissions.",
                                percent=0,
                            )
                        except Exception:
                            pass
            if intent_res.intent == "shopping" and intent_res.action in ("open_item", "open_link", "buy_now"):
                from core.shopping_agent import get_shopping_agent
                agent = get_shopping_agent()
                target_plat = intent_res.parameters.get("platform")
                target_mode = intent_res.parameters.get("mode", "pc")
                res = agent.open_last_item(platform=target_plat, mode=target_mode)
                if res.get("success"):
                    prod_title = res.get("item", {}).get("title", "product")[:40]
                    plat_name = str(res.get("platform") or "store").capitalize()
                    dest = "on your phone" if target_mode == "phone" else "in your browser"
                    self.speak(f"Opened the {plat_name} page for {prod_title} {dest}, sir.")
                else:
                    self.speak(res.get("error") or "No recent shopping item found to open, sir.")
                return

            if intent_res.intent == "shopping":
                query_prod = str(intent_res.parameters.get("query") or text)
                target_platform = str(intent_res.parameters.get("platform") or "both").lower()
                self.speak(intent_res.voice_ack or f"Scanning e-commerce deals for {query_prod}, sir.")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(
                        f"Shopping Agent: {query_prod}",
                        [
                            "Search Amazon India & Flipkart",
                            "Cross-compare prices & delivery speeds",
                            "Extract customer reviews (Rufus-style)",
                            "Launch top item link in browser",
                            "Generate interactive HUD deliverable",
                        ],
                        source=source or "local"
                    )

                def _run_shopping():
                    try:
                        from core.shopping_agent import get_shopping_agent
                        agent = get_shopping_agent()
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Scanning stores...", percent=35)

                        if target_platform == "amazon":
                            amz = agent.search_amazon_playwright(query_prod, limit=4)
                            flp = []
                        elif target_platform == "flipkart":
                            amz = []
                            flp = agent.search_flipkart_playwright(query_prod, limit=4)
                        else:
                            both = agent.search_both_parallel(query_prod, limit_per_store=3)
                            amz = both.get("amazon", [])
                            flp = both.get("flipkart", [])

                        if not amz and not flp:
                            msg = f"I couldn't find live listings for '{query_prod}' on Amazon or Flipkart right now, sir."
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(status="No Products Found", output=msg, percent=0)
                            self.speak(msg)
                            return

                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Synthesizing deals...", percent=75)

                        synthesis = agent.synthesize_rufus_recommendation(query_prod, amz, flp)
                        card_html = agent.generate_hud_shopping_card(query_prod, synthesis, amz, flp)

                        best = synthesis.get("best_overall")
                        verdict = synthesis.get("verdict", "")
                        voice_msg = synthesis.get("voice_summary", "")

                        # Automatically launch top recommended product link in default browser!
                        if best and best.url:
                            agent.execute_cart_or_buy(best.url, platform=best.platform, mode="pc")

                        if hasattr(self.ui, "update_task_workspace"):
                            out_summary = f"Top Pick: {best.title if best else 'Recommended'}\nPrice: ₹{best.price:,.0f} ({best.platform.capitalize() if best else ''})\n\n{verdict}"
                            self.ui.update_task_workspace(status="Comparison Complete & Opened in Browser", output=out_summary, percent=100)

                        if hasattr(self.ui, "show_hud_deliverable"):
                            self.ui.show_hud_deliverable(
                                title=f"Shopping: {query_prod[:28]}",
                                summary=verdict,
                                bullets=[
                                    f"Top Pick: {best.title[:45]} (₹{best.price:,.0f})" if best else "",
                                    f"Platform: {best.platform.capitalize() if best else ''}",
                                    f"Deal: {best.badge if best and best.badge else 'In Stock'}",
                                    "Status: Opened in browser",
                                ],
                                file_path=card_html,
                                kind="shopping"
                            )

                        if voice_msg:
                            self.speak(voice_msg + f" I have opened the {best.platform.capitalize()} listing in your browser, sir.")
                        elif best:
                            self.speak(f"The best option is {best.title[:45]} on {best.platform.capitalize()} for ₹{best.price:,.0f}. I've opened the link in your browser and loaded the comparison card on your HUD, sir.")

                    except Exception as exc:
                        self.ui.write_log(f"ERR: Shopping agent failed: {exc}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Search Failed", output=str(exc), percent=0)
                        self.speak("I encountered an issue searching for that item, sir. Please check the network connection.")

            if intent_res.intent == "flowstate":
                fs_action = str(intent_res.action or "snapshot").lower()
                ws_name = str(intent_res.parameters.get("name") or "Main Workspace")
                self.speak(intent_res.voice_ack or f"Processing FlowState workspace '{ws_name}'...")

                def _run_flowstate():
                    try:
                        from core.flowstate import get_flowstate_manager
                        manager = get_flowstate_manager()

                        if fs_action in ("snapshot", "save", "create"):
                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    f"FlowState: Snapshot '{ws_name}'",
                                    ["Enumerate running apps", "Extract Chrome & Edge tabs", "Record VS Code workspaces", "Save to persistent storage"],
                                    source=source or "local"
                                )
                            res = manager.snapshot_workspace(ws_name)
                            apps_count = res.get("apps_count", 0)
                            tabs_count = res.get("chrome_tabs_count", 0) + res.get("edge_tabs_count", 0)
                            workspaces = res.get("vscode_workspaces", [])
                            summary = f"Saved '{ws_name}'\n• {apps_count} desktop applications\n• {tabs_count} active browser tabs\n• {len(workspaces)} code projects\n\nSurvives reboots permanently."

                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(status="Workspace Snapshotted", output=summary, percent=100)

                            if hasattr(self.ui, "show_hud_deliverable"):
                                self.ui.show_hud_deliverable(
                                    title=f"FlowState: {ws_name}",
                                    summary=f"Snapshot created at {res.get('created_str')}",
                                    bullets=[
                                        f"Apps: {apps_count} running",
                                        f"Browser Tabs: {tabs_count} active",
                                        f"Projects: {len(workspaces)} folders",
                                        "Status: Saved to persistent disk",
                                    ],
                                    kind="flowstate"
                                )
                            self.speak(f"Workspace '{ws_name}' has been snapshotted with {apps_count} apps and {tabs_count} browser tabs, sir. You can reboot anytime.")

                        elif fs_action in ("restore", "load", "switch"):
                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    f"FlowState: Restore '{ws_name}'",
                                    ["Load snapshot from disk", "Relaunch Chrome & Edge tabs", "Relaunch VS Code projects", "Relaunch desktop applications"],
                                    source=source or "local"
                                )
                            res = manager.restore_workspace(ws_name)
                            if res.get("success"):
                                items = res.get("restored_items", [])
                                summary = f"Restored '{ws_name}'\n" + "\n".join([f"• {it}" for it in items])
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Workspace Restored", output=summary, percent=100)
                                self.speak(f"Restored workspace '{ws_name}' with {len(items)} applications and tabs, sir.")
                            else:
                                err = res.get("error", "Workspace not found.")
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Restore Failed", output=err, percent=0)
                                self.speak(f"Could not restore workspace '{ws_name}': {err}")

                        elif fs_action in ("list", "show"):
                            workspaces = manager.list_workspaces()
                            if workspaces:
                                names = [w["name"] for w in workspaces]
                                summary = "Saved FlowState Restoration Points:\n" + "\n".join([
                                    f"• {w['name']} ({w['apps_count']} apps, {w['tabs_count']} tabs, created {w['created_str']})"
                                    for w in workspaces
                                ])
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Saved Workspaces", output=summary, percent=100)
                                self.speak(f"You have {len(workspaces)} saved workspaces: {', '.join(names[:3])}, sir.")
                            else:
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="No Workspaces", output="No saved FlowState restoration points found.", percent=100)
                                self.speak("You don't have any saved workspace restoration points yet, sir.")

                    except Exception as exc:
                        self.ui.write_log(f"ERR: FlowState failed: {exc}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="FlowState Error", output=str(exc), percent=0)
                        self.speak(f"FlowState encountered an error: {exc}")

                threading.Thread(target=_run_flowstate, daemon=True).start()
                return

            if intent_res.intent == "omni_planner":
                plan_goal = str(intent_res.parameters.get("goal") or text)
                self.speak(intent_res.voice_ack or "Executing multi-step system plan...")

                def _run_omni_planner():
                    try:
                        from core.omni_planner import get_omni_planner
                        planner = get_omni_planner()
                        steps = planner.decompose_goal(plan_goal)
                        step_descs = [f"{s.subsystem.capitalize()}: {s.description}" for s in steps]

                        if hasattr(self.ui, "begin_task_workspace"):
                            self.ui.begin_task_workspace(
                                f"OmniPlanner: {plan_goal[:35]}",
                                step_descs,
                                source=source or "local"
                            )

                        report = planner.execute_plan(plan_goal, steps=steps)

                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(
                                status=f"Completed {report.successful_steps}/{report.total_steps} Steps",
                                output=report.executive_briefing,
                                percent=100
                            )

                        self.speak(report.executive_briefing)

                    except Exception as exc:
                        self.ui.write_log(f"ERR: OmniPlanner failed: {exc}")
                        self.speak(f"OmniPlanner encountered an issue: {exc}")

                threading.Thread(target=_run_omni_planner, daemon=True, name="omni-planner").start()
                return

            if intent_res.intent == "reverse_engineer":
                target = str(intent_res.parameters.get("target") or text)
                action = str(intent_res.action or intent_res.parameters.get("action") or "analyze")
                feature = str(intent_res.parameters.get("feature") or "")
                dest = str(intent_res.parameters.get("destination") or "")
                self.speak(intent_res.voice_ack or "Initiating reverse engineering...")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(
                        f"Reverse Engineering: {target[:30]}",
                        ["Connecting to target", "Inspecting DOM / Binary layout", "Extracting API surface & schemas", "Synthesizing output"],
                        source=source or "local"
                    )

                def _run_re():
                    try:
                        from actions.reverse_engineer import reverse_engineer
                        res = reverse_engineer(
                            {"target": target, "action": action, "feature": feature, "destination": dest},
                            player=self.ui,
                            speak=self.speak
                        )
                        self.ui.write_log(res)
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Complete", output=res[:300], percent=100)
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Reverse engineering failed: {exc}")
                        self.speak(f"Reverse engineering encountered an error: {exc}")

                threading.Thread(target=_run_re, daemon=True, name="reverse-engineer-worker").start()
                return

            if intent_res.intent == "generate_image":
                img_prompt = str(intent_res.parameters.get("prompt") or text)
                img_style = str(intent_res.parameters.get("style") or "photorealistic")
                self.speak(intent_res.voice_ack or "Generating your image now, sir...")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(
                        f"Image Synthesis: {img_prompt[:25]}",
                        ["Refining neural diffusion prompt", "Synthesizing high-res image", "Saving to Desktop", "Rendering HUD preview"],
                        source=source or "local"
                    )

                def _run_img():
                    try:
                        from actions.image_generator import generate_image
                        res = generate_image(
                            {"prompt": img_prompt, "style": img_style},
                            player=self.ui,
                            speak=self.speak
                        )
                        self.ui.write_log(res)
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Render Complete", output="Saved to Desktop/Carbon_Images", percent=100)
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Image generation failed: {exc}")
                        self.speak(f"Image generation encountered an error: {exc}")

                threading.Thread(target=_run_img, daemon=True, name="image-gen-worker").start()
                return

            if intent_res.intent == "study_guard":
                sg_action = str(intent_res.action or "start").lower()
                sg_duration = int(intent_res.parameters.get("duration", 25))
                sg_subject = str(intent_res.parameters.get("subject", "Focus Sprint"))
                sg_lofi = bool(intent_res.parameters.get("lofi", False))
                sg_timer_only = bool(intent_res.parameters.get("timer_only", False))

                if sg_action not in ("start", "begin", "launch"):
                    self.speak(intent_res.voice_ack or "Processing StudyGuard...")

                def _run_study_guard():
                    try:
                        from core.study_guard import get_study_guard_manager
                        manager = get_study_guard_manager()

                        if sg_action in ("start", "begin", "launch"):
                            def _hud_update(status_text: str, pct: int):
                                try:
                                    if hasattr(self.ui, "update_task_workspace"):
                                        self.ui.update_task_workspace(status=status_text, percent=pct)
                                except Exception:
                                    pass

                            res = manager.start_session(
                                duration_minutes=sg_duration,
                                subject=sg_subject,
                                play_lofi=sg_lofi,
                                timer_only=sg_timer_only,
                                speak_cb=self.speak,
                                hud_update_cb=_hud_update
                            )
                            if res.get("success"):
                                mode_lbl = "Pomodoro Focus Timer" if sg_timer_only else "MediaPipe Face Sentinel"
                                if hasattr(self.ui, "begin_task_workspace"):
                                    self.ui.begin_task_workspace(
                                        f"StudyGuard: {sg_subject} ({sg_duration}m)",
                                        [
                                            f"Mode: {mode_lbl}",
                                            "Track Eye Aspect Ratio & posture" if not sg_timer_only else "Pomodoro countdown active",
                                            "Monitor distractions & flow state" if not sg_timer_only else "Silent focus interval",
                                            "Log sprint analytics to Circuit HUD"
                                        ],
                                        source=source or "local"
                                    )
                                self.speak(res.get("message", f"Study session started for {sg_duration} minutes."))
                            else:
                                err_msg = res.get("message", "Study session could not start.")
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Startup Blocked", output=err_msg, percent=0)
                                self.speak(err_msg)

                        elif sg_action in ("stop", "end", "finish"):
                            res = manager.stop_session()
                            if res.get("success"):
                                stats = res.get("stats", {})
                                card_path = res.get("card_path")
                                summary = res.get("summary", "")
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Session Finished", output=summary, percent=100)
                                if hasattr(self.ui, "show_hud_deliverable"):
                                    self.ui.show_hud_deliverable(
                                        title=f"Study: {stats.get('subject', 'Sprint')}",
                                        summary=f"Focus Efficiency: {stats.get('focus_score')}%\nTotal Time: {int(stats.get('total_seconds', 0) // 60)}m",
                                        bullets=[
                                            f"Focus Score: {stats.get('focus_score')}%",
                                            f"Focus Time: {int(stats.get('active_focus_seconds', 0) // 60)} minutes",
                                            f"Sleep Alerts: {stats.get('sleep_alerts', 0)}",
                                            f"Phone Distractions: {stats.get('phone_alerts', 0)}",
                                        ],
                                        file_path=card_path,
                                        kind="study_guard"
                                    )
                                self.speak(f"Study session finished, sir! Your focus score was {stats.get('focus_score')} percent.")
                            else:
                                self.speak(res.get("message", "No active study session to stop."))

                        elif sg_action in ("pause", "hold"):
                            manager.pause_session()

                        elif sg_action in ("resume", "continue"):
                            manager.resume_session()

                        elif sg_action in ("status", "stats"):
                            st = manager.get_status()
                            if st.get("is_active"):
                                stats = st.get("stats", {})
                                self.speak(f"Session '{stats.get('subject')}' is active with a focus score of {stats.get('focus_score')} percent, sir.")
                            else:
                                self.speak("No study session is currently running, sir.")

                    except Exception as exc:
                        self.ui.write_log(f"ERR: StudyGuard failed: {exc}")
                        self.speak(f"StudyGuard encountered an issue: {exc}")

                threading.Thread(target=_run_study_guard, daemon=True, name="study-guard").start()
                return

            if intent_res.intent == "game_sentinel":
                gs_action = str(intent_res.action or "clean_ram").lower()
                gs_game = str(intent_res.parameters.get("game_name") or "Gaming Session")

                def _run_game_sentinel():
                    try:
                        from core.game_sentinel import get_game_sentinel_manager
                        manager = get_game_sentinel_manager()

                        if gs_action in ("start", "enable", "on", "activate", "boost"):
                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    f"Game Sentinel: {gs_game}",
                                    [
                                        "Engage Ultimate Performance Power Plan",
                                        "Elevate game process thread priority to High",
                                        "Execute Mem Reduct deep memory & standby purge",
                                        "Silence non-critical desktop notifications"
                                    ],
                                    source=source or "local"
                                )
                            res = manager.activate_game_mode(game_name=gs_game, manual=True, speak=False)
                            ram_freed = res.get("ram_cleaned", {}).get("freed_mb", 0)
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(
                                    status="Turbo Boost Engaged",
                                    output=f"RAM Purged: {ram_freed} MB | Power: {res.get('power_plan')} | Priority: HIGH",
                                    percent=100
                                )
                            self.speak(res.get("message"))

                        elif gs_action in ("stop", "disable", "off", "deactivate", "exit"):
                            res = manager.deactivate_game_mode(manual=True, speak=False)
                            if res.get("success"):
                                if hasattr(self.ui, "update_task_workspace"):
                                    self.ui.update_task_workspace(status="Game Mode Disengaged", percent=100)
                                self.speak(res.get("message"))
                            else:
                                self.speak("Game mode is not currently active, sir.")

                        elif gs_action in ("clean_ram", "purge_ram", "mem_reduct", "free_ram", "clear_ram"):
                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    "Mem Reduct RAM Cleaner",
                                    [
                                        "Query system working sets & processes",
                                        "Empty process working sets via K32EmptyWorkingSet",
                                        "Purge Windows Standby List & Modified Page List",
                                        "Calculate freed physical memory"
                                    ],
                                    source=source or "local"
                                )
                            res = manager.clean_ram_now(speak=False)
                            stats = res.get("stats", {})
                            if hasattr(self.ui, "finish_task_workspace"):
                                self.ui.finish_task_workspace(
                                    result=res.get("message"),
                                    status=f"Freed {stats.get('freed_mb', 0)} MB ({stats.get('before_percent')}% -> {stats.get('after_percent')}%)",
                                    percent=100
                                )
                            self.speak(res.get("message"))

                        elif gs_action in ("status", "telemetry"):
                            st = manager.get_status()
                            act = "Active" if st.get("is_game_mode_active") else "Idle"
                            gname = f" for '{st.get('active_game_name')}'" if st.get("active_game_name") else ""
                            self.speak(f"Game Sentinel is {act}{gname}. RAM usage is at {st.get('ram_percent')} percent.")

                    except Exception as exc:
                        self.ui.write_log(f"ERR: Game Sentinel failed: {exc}")
                        self.speak(f"Game Sentinel encountered an issue: {exc}")

                threading.Thread(target=_run_game_sentinel, daemon=True, name="game-sentinel").start()
                return

            if intent_res.intent == "net_sentinel":
                ns_action = str(intent_res.action or "scan_network").lower()
                ns_target = str(intent_res.parameters.get("target") or "")
                self.speak(intent_res.voice_ack or "Executing NetSentinel...")

                def _run_net_sentinel():
                    try:
                        from core.net_sentinel import get_net_sentinel
                        sentinel = get_net_sentinel()

                        if ns_action in ("scan_network", "scan_wifi", "scan_lan", "devices", "radar"):
                            # Immediately pop up the tactical Net-Radar in active sweep mode
                            if hasattr(self.ui, "show_radar_hud"):
                                self.ui.show_radar_hud(sentinel.last_scan_result or {})

                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    "NetSentinel: Subnet Topology Audit",
                                    [
                                        "Activate Ultron Net-Radar Scope",
                                        "Sweep /24 subnet addresses via SendARP",
                                        "Resolve OUI hardware vendors & open service ports",
                                        "Render interactive Cyberpunk Network Map"
                                    ],
                                    source=source or "local"
                                )
                            res = sentinel.scan_local_network(deep=False)
                            card_path = res.get("card_path")
                            num_devs = res.get("total_devices_found", 0)
                            gw_ip = res.get("gateway_ip", "192.168.0.1")
                            router_vendor = res.get("router", {}).get("vendor", "Router")

                            # Push live discovered devices to the Radar HUD
                            if hasattr(self.ui, "show_radar_hud"):
                                self.ui.show_radar_hud(res)

                            summary_msg = f"Network scan complete: Discovered {num_devs} active devices on your LAN through gateway {gw_ip} ({router_vendor})."
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(
                                    status=f"{num_devs} Devices Online",
                                    output=summary_msg,
                                    percent=100
                                )
                            if card_path and hasattr(self.ui, "show_hud_deliverable"):
                                self.ui.show_hud_deliverable(
                                    title=f"Network Topology: {gw_ip}",
                                    summary=f"Discovered {num_devs} connected devices on {res.get('subnet')}",
                                    bullets=[
                                        f"Gateway: {gw_ip} ({router_vendor})",
                                        f"Public IP: {res.get('internet', {}).get('public_ip')}",
                                        f"ISP: {res.get('internet', {}).get('isp')}",
                                        f"Active LAN Nodes: {num_devs}",
                                    ],
                                    file_path=str(card_path),
                                    kind="net_sentinel"
                                )
                            self.speak(f"Scan complete, sir. Discovered {num_devs} devices connected to your {router_vendor} router. Radar scope is active.")

                        elif ns_action in ("connect_all_devices", "connect_all", "link_devices", "mesh_connect", "broadcast_online"):
                            # Immediately display the tactical Radar HUD
                            if hasattr(self.ui, "show_radar_hud"):
                                self.ui.show_radar_hud(sentinel.last_scan_result or {})

                            if hasattr(self.ui, "begin_task_workspace"):
                                self.ui.begin_task_workspace(
                                    "NetSentinel: Zero-Touch Mesh Sync",
                                    [
                                        "Broadcast Carbon Online beacon across subnet",
                                        "Probe SSDP, Cast & UPnP services on LAN endpoints",
                                        "Establish zero-install device telemetry mesh",
                                        "Synchronize Radar HUD device status"
                                    ],
                                    source=source or "local"
                                )

                            c_res = sentinel.connect_all_devices("Carbon AI Online // Node Linked")
                            linked_devs = c_res.get("total_devices_linked", 0)

                            # Push updated linked devices to Radar HUD
                            if hasattr(self.ui, "show_radar_hud"):
                                self.ui.show_radar_hud(sentinel.last_scan_result or {})

                            msg = f"Network mesh online: Connected {linked_devs} devices. Broadcast notification transmitted across LAN."
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(
                                    status=f"{linked_devs} Devices Linked",
                                    output=msg,
                                    percent=100
                                )
                            self.speak(f"Network mesh synchronized, sir. Linked with {linked_devs} devices across your network. Online notification broadcasted.")

                        elif ns_action in ("inspect_router", "router"):
                            res = sentinel.inspect_router()
                            open_p = res.get("open_ports", [])
                            r_msg = (
                                f"Router at {res.get('gateway_ip')} is a {res.get('vendor')} gateway. "
                                f"Open ports: {open_p}. Web administration console is active."
                            )
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(status=f"Router: {res.get('vendor')}", output=r_msg, percent=100)
                            self.speak(r_msg)

                        elif ns_action in ("internet_status", "internet", "public_ip"):
                            tele = sentinel.get_internet_telemetry()
                            stat = "Online" if tele.get("connected") else "Offline"
                            i_msg = (
                                f"Internet uplink is {stat}, sir. Public IP is {tele.get('public_ip')} "
                                f"via {tele.get('isp')} in {tele.get('city')}, with {tele.get('ping_latency_ms')} milliseconds latency."
                            )
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(status=f"Internet: {stat}", output=i_msg, percent=100)
                            self.speak(i_msg)

                        elif ns_action in ("wake_device", "wake_on_lan"):
                            if not ns_target:
                                self.speak("Please specify the target MAC address to wake, sir.")
                                return
                            w_res = sentinel.wake_on_lan(ns_target)
                            self.speak(w_res.get("message", "Wake-on-LAN packet transmitted."))

                        elif ns_action == "ping":
                            p_res = sentinel.ping_target(ns_target or "1.1.1.1")
                            p_msg = f"Host {p_res.get('target')} is {p_res.get('status')} with average latency of {p_res.get('avg_latency_ms')} milliseconds."
                            self.speak(p_msg)

                    except Exception as exc:
                        self.ui.write_log(f"ERR: NetSentinel failed: {exc}")
                        self.speak(f"NetSentinel encountered an issue: {exc}")

                threading.Thread(target=_run_net_sentinel, daemon=True, name="net-sentinel").start()
                return

            if intent_res.intent == "space_cleaner":
                sc_action = str(intent_res.action or "open_sentinel").lower()
                self.speak(intent_res.voice_ack or "Initializing Carbon Storage Sentinel...")

                def _run_space_cleaner():
                    try:
                        from core.space_cleaner import get_space_cleaner
                        cleaner = get_space_cleaner()

                        # Pop up Storage Sentinel HUD overlay or standalone window
                        if hasattr(self.ui, "show_space_cleaner_hud"):
                            self.ui.show_space_cleaner_hud()
                        else:
                            from core.space_cleaner_hud import show_space_cleaner_hud
                            show_space_cleaner_hud()

                        if hasattr(self.ui, "begin_task_workspace"):
                            self.ui.begin_task_workspace(
                                "Storage Sentinel: Interactive Disk Audit",
                                [
                                    "Project Radial Sunburst Storage Topography",
                                    "Audit System Temp, Browser Shader Caches & Crash Logs",
                                    "Calculate Safe Reclaimable Clusters",
                                    "Safely Purge Volatile Bloat"
                                ],
                                source=source or "local"
                            )

                        telemetry = cleaner.get_disk_telemetry()
                        drives = telemetry.get("drives", [])
                        primary_drive = drives[0] if drives else {}
                        free_gb = primary_drive.get("free_gb", 0)
                        total_gb = primary_drive.get("total_gb", 0)
                        pct_used = primary_drive.get("percent_used", 0)

                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(
                                status=f"{free_gb} GB Free / {total_gb} GB Total",
                                output=f"Storage Sentinel active. Primary disk has {free_gb} GB free ({100 - pct_used:.1f}% available). Interactive Sunburst scope ready.",
                                percent=100
                            )
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Storage Sentinel failed: {exc}")
                        self.speak(f"Storage Sentinel encountered an issue: {exc}")

                threading.Thread(target=_run_space_cleaner, daemon=True, name="space-cleaner").start()
                return

            if intent_res.intent == "presentation":
                presentation_topic = str(intent_res.parameters.get("topic") or text)
                self.speak(intent_res.voice_ack or "Designing your presentation slides...")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(
                        text,
                        ["Researching topic", "Outlining slides", "Applying typography & theme", "Generating PowerPoint deck"],
                        source=source or "local"
                    )
                def _run_presentation():
                    try:
                        from actions.office_generator import generate_presentation_from_prompt
                        res = generate_presentation_from_prompt(presentation_topic, player=self.ui, speak=self.speak)
                        self.ui.write_log(f"[CarbonOffice] {res}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Presentation Completed", output=res, percent=100)
                        self.speak("Your presentation has been created and saved to Desktop, sir.")
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Presentation generation failed: {exc}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Generation Failed", output=str(exc), percent=0)
                        self.speak("There was an issue creating the presentation, sir. Please check the logs.")
                threading.Thread(target=_run_presentation, daemon=True).start()
                return

            if intent_res.intent == "spreadsheet":
                sheet_topic = str(intent_res.parameters.get("topic") or text)
                self.speak(intent_res.voice_ack or "Building your spreadsheet workbook...")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(
                        text,
                        ["Analyzing data structure", "Defining headers & formulas", "Formatting workbook", "Saving Excel spreadsheet"],
                        source=source or "local"
                    )
                def _run_spreadsheet():
                    try:
                        from actions.office_generator import generate_spreadsheet_from_prompt
                        res = generate_spreadsheet_from_prompt(sheet_topic, player=self.ui, speak=self.speak)
                        self.ui.write_log(f"[CarbonOffice] {res}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Spreadsheet Completed", output=res, percent=100)
                        self.speak("Your spreadsheet workbook has been created and saved to Desktop, sir.")
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Spreadsheet generation failed: {exc}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Generation Failed", output=str(exc), percent=0)
                        self.speak("There was an issue creating the spreadsheet, sir. Please check the logs.")
                threading.Thread(target=_run_spreadsheet, daemon=True).start()
                return

            if intent_res.intent == "developer_agent":
                developer_settings = self.ui._load_app_settings() if hasattr(self.ui, "_load_app_settings") else {}
                developer_workspace = str(developer_settings.get("developer_mode_workspace", "")).strip()
                if not developer_workspace:
                    developer_workspace = str(Path.home() / "Desktop" / "CarbonProjects")
                    Path(developer_workspace).mkdir(parents=True, exist_ok=True)

                self.speak(intent_res.voice_ack or "Working on your project with Carbon Dev...")
                if hasattr(self.ui, "begin_task_workspace"):
                    self.ui.begin_task_workspace(text, ["Analyzing specifications", "Scaffolding files", "Writing code", "Verifying build"], source=source or "local")

                def _run_carbon_dev():
                    try:
                        import webbrowser
                        from actions.carbon_dev_agent import run_dev_agent
                        res = run_dev_agent({
                            "description": text,
                            "workspace_path": developer_workspace
                        }, speak=self.speak)
                        self.ui.write_log(f"[CarbonDev] {res[:400]}")
                        if "encountered an error during inference" in res or "LLM error:" in res:
                            if hasattr(self.ui, "update_task_workspace"):
                                self.ui.update_task_workspace(status="Build Error", output=res, percent=0)
                            self.speak("There was an error building the project, sir. Please check the logs.")
                            return
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Project Completed", output=res, percent=100)
                        folder_display = developer_workspace
                        try:
                            folder_display = Path(developer_workspace).name or developer_workspace
                        except Exception:
                            pass
                        self.speak(f"Your project has been completed and saved to {folder_display}, sir.")
                        try:
                            idx_path = Path(developer_workspace) / "index.html"
                            if idx_path.exists():
                                webbrowser.open(str(idx_path.resolve()))
                        except Exception:
                            pass
                    except Exception as exc:
                        self.ui.write_log(f"ERR: Carbon Dev failed: {exc}")
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Build Failed", output=str(exc), percent=0)
                        self.speak("There was an issue building the project, sir. Please check the logs.")
                threading.Thread(target=_run_carbon_dev, daemon=True).start()
                return

        except Exception as _dispatcher_exc:
            print(f"[Dispatcher] Warning: Intent dispatcher error, falling back to legacy rules: {_dispatcher_exc}")

        # Check for dynamic/evolved skill execution (e.g. specialized installed skills)
        try:
            from core.dynamic_registry import DynamicToolRegistry
            matched = DynamicToolRegistry.find_matching_skill(text)
            if matched:
                skill_name, skill_args = matched
                self.speak(f"Running {skill_name.replace('_', ' ')}.")
                def _run_dynamic_feature():
                    try:
                        res = DynamicToolRegistry.execute_sync(skill_name, skill_args or {})
                        out_text = ""
                        if isinstance(res, dict):
                            out_text = str(res.get("summary") or res.get("output") or res.get("text") or res).strip()
                        else:
                            out_text = str(res).strip()
                        self.ui.write_log(f"Carbon Atom [{skill_name}]:\n{out_text}")
                        if hasattr(self.ui, "finish_task_workspace"):
                            self.ui.finish_task_workspace(out_text, f"{skill_name} completed.", 100)
                        if hasattr(self.ui, "show_hud_deliverable"):
                            self.ui.show_hud_deliverable(
                                title=f"{skill_name.upper()} DELIVERABLE",
                                summary=out_text,
                                kind=skill_name
                            )
                        # Speak first line as voice response
                        first_line = out_text.strip().splitlines()[0] if out_text.strip() else "Task completed."
                        if len(first_line) > 120:
                            first_line = first_line[:115] + "..."
                        self.speak(first_line)
                    except Exception as err:
                        self.ui.write_log(f"ERR: {skill_name} failed: {err}")
                        self.speak(f"Error running {skill_name}: {err}")
                threading.Thread(target=_run_dynamic_feature, daemon=True, name=f"skill-{skill_name}").start()
                return
        except Exception as e_dyn:
            print(f"[Registry] Match error: {e_dyn}")

        # Carbon Connect Mobile Routing (fallback intercept)
        if source != "instagram" and self._handle_carbon_connect_command(text, source=source or "local"):
            return

        developer_settings = self.ui._load_app_settings() if hasattr(self.ui, "_load_app_settings") else {}
        developer_workspace = str(developer_settings.get("developer_mode_workspace", "")).strip()
        if not developer_workspace:
            developer_workspace = str(Path.home() / "Desktop" / "CarbonProjects")
            Path(developer_workspace).mkdir(parents=True, exist_ok=True)

        presentation_request = _looks_like_presentation_request(text)
        spreadsheet_request = _looks_like_spreadsheet_request(text)

        if presentation_request:
            self.speak("Designing your presentation slides...")
            if hasattr(self.ui, "begin_task_workspace"):
                self.ui.begin_task_workspace(
                    text,
                    ["Researching topic", "Outlining slides", "Applying typography & theme", "Generating PowerPoint deck"],
                    source=source or "local"
                )

            def _run_presentation():
                try:
                    from actions.office_generator import generate_presentation_from_prompt
                    res = generate_presentation_from_prompt(text, player=self.ui, speak=self.speak)
                    self.ui.write_log(f"[CarbonOffice] {res}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Presentation Completed", output=res, percent=100)
                    self.speak("Your presentation has been created and saved to Desktop, sir.")
                except Exception as exc:
                    self.ui.write_log(f"ERR: Presentation generation failed: {exc}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Generation Failed", output=str(exc), percent=0)
                    self.speak("There was an issue creating the presentation, sir. Please check the logs.")

            threading.Thread(target=_run_presentation, daemon=True).start()
            return

        if spreadsheet_request:
            self.speak("Building your spreadsheet workbook...")
            if hasattr(self.ui, "begin_task_workspace"):
                self.ui.begin_task_workspace(
                    text,
                    ["Analyzing data structure", "Defining headers & formulas", "Formatting workbook", "Saving Excel spreadsheet"],
                    source=source or "local"
                )

            def _run_spreadsheet():
                try:
                    from actions.office_generator import generate_spreadsheet_from_prompt
                    res = generate_spreadsheet_from_prompt(text, player=self.ui, speak=self.speak)
                    self.ui.write_log(f"[CarbonOffice] {res}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Spreadsheet Completed", output=res, percent=100)
                    self.speak("Your spreadsheet workbook has been created and saved to Desktop, sir.")
                except Exception as exc:
                    self.ui.write_log(f"ERR: Spreadsheet generation failed: {exc}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Generation Failed", output=str(exc), percent=0)
                    self.speak("There was an issue creating the spreadsheet, sir. Please check the logs.")

            threading.Thread(target=_run_spreadsheet, daemon=True).start()
            return

        website_request = _looks_like_website_request(text)
        code_request = (not presentation_request and not spreadsheet_request) and _looks_like_code_request(text) and any(re.search(rf"\b{re.escape(w)}\b", text.lower()) for w in ("app", "website", "web", "program", "script", "project", "game", "calc", "html", "react"))

        if website_request or code_request:
            self.speak("Working on your project with Carbon Dev...")
            if hasattr(self.ui, "begin_task_workspace"):
                self.ui.begin_task_workspace(text, ["Analyzing specifications", "Scaffolding files", "Writing code", "Verifying build"], source=source or "local")

            def _run_carbon_dev():
                try:
                    import webbrowser
                    from actions.carbon_dev_agent import run_dev_agent
                    res = run_dev_agent({
                        "description": text,
                        "workspace_path": developer_workspace
                    }, speak=self.speak)
                    self.ui.write_log(f"[CarbonDev] {res[:400]}")

                    if "encountered an error during inference" in res or "LLM error:" in res:
                        if hasattr(self.ui, "update_task_workspace"):
                            self.ui.update_task_workspace(status="Build Error", output=res, percent=0)
                        self.speak("There was an error building the project, sir. Please check the logs.")
                        return

                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Project Completed", output=res, percent=100)

                    folder_display = developer_workspace
                    try:
                        folder_display = Path(developer_workspace).name or developer_workspace
                    except Exception:
                        pass

                    self.speak(f"Your project has been completed and saved to {folder_display}, sir.")

                    # Auto-open index.html in browser if created
                    try:
                        idx_path = Path(developer_workspace) / "index.html"
                        if idx_path.exists():
                            webbrowser.open(str(idx_path.resolve()))
                    except Exception:
                        pass
                except Exception as exc:
                    self.ui.write_log(f"ERR: Carbon Dev failed: {exc}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Build Failed", output=str(exc), percent=0)
                    self.speak("There was an issue building the project, sir. Please check the logs.")

            threading.Thread(target=_run_carbon_dev, daemon=True).start()
            return

        # Google Workspace Direct Command Handling (Gmail & Calendar checks)
        lower_cmd = text.lower().strip()
        is_email_check = any(phrase in lower_cmd for phrase in ("check email", "check my email", "unread email", "read email", "my inbox", "check inbox", "show emails"))
        is_calendar_check = any(phrase in lower_cmd for phrase in ("my schedule", "what's on my calendar", "check calendar", "my meetings", "schedule today", "events today"))

        if is_email_check:
            self.speak("Checking your Gmail inbox, sir...")
            if hasattr(self.ui, "begin_task_workspace"):
                self.ui.begin_task_workspace(
                    text,
                    ["Connecting to Gmail", "Fetching unread messages", "Parsing headers & body", "Summarizing inbox"],
                    source=source or "local"
                )
            def _run_gw_email():
                try:
                    from actions.google_workspace_mcp import google_workspace
                    res = google_workspace({"service": "gmail", "action": "unread"}, player=self.ui, speak=self.speak)
                    self.ui.write_log(f"[GoogleWorkspace] {res}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Email Check Completed", output=res, percent=100)
                    self.speak("Here are your latest emails, sir.")
                except Exception as exc:
                    self.ui.write_log(f"ERR: Gmail check failed: {exc}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Email Check Failed", output=str(exc), percent=0)
                    self.speak("Unable to check emails. Please ensure your credentials are set up in Settings.")
            threading.Thread(target=_run_gw_email, daemon=True).start()
            return

        if is_calendar_check:
            self.speak("Checking your calendar schedule...")
            if hasattr(self.ui, "begin_task_workspace"):
                self.ui.begin_task_workspace(
                    text,
                    ["Connecting to Calendar", "Retrieving scheduled events", "Formatting timeline"],
                    source=source or "local"
                )
            def _run_gw_calendar():
                try:
                    from actions.google_workspace_mcp import google_workspace
                    res = google_workspace({"service": "calendar", "action": "list"}, player=self.ui, speak=self.speak)
                    self.ui.write_log(f"[GoogleWorkspace] {res}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Schedule Retrieved", output=res, percent=100)
                    self.speak("Here is your schedule, sir.")
                except Exception as exc:
                    self.ui.write_log(f"ERR: Calendar check failed: {exc}")
                    if hasattr(self.ui, "update_task_workspace"):
                        self.ui.update_task_workspace(status="Schedule Check Failed", output=str(exc), percent=0)
                    self.speak("There was an issue checking your schedule, sir.")
            threading.Thread(target=_run_gw_calendar, daemon=True).start()
            return

        # OS Hardware & Diagnostics Direct Command Handling (0 background API credits)
        is_ram_check = any(p in lower_cmd for p in ("eating my ram", "ram hogs", "memory hogs", "check ram", "ram usage", "memory usage", "who is using ram"))
        is_battery_check = any(p in lower_cmd for p in ("battery health", "check battery", "battery status", "battery percentage", "is laptop charging", "how much battery"))
        is_brightness_req = any(p in lower_cmd for p in ("dim screen", "dim monitor", "increase brightness", "lower brightness", "set brightness", "screen brightness"))
        is_kill_req = (lower_cmd.startswith("kill ") or lower_cmd.startswith("terminate ") or lower_cmd.startswith("force kill ")) and len(lower_cmd.split()) <= 4
        is_diag_req = any(p in lower_cmd for p in ("system status", "system diagnostics", "hardware status", "computer vitals", "pc diagnostics"))

        if is_ram_check:
            self.speak("Scanning memory consumers...")
            def _run_ram():
                from actions.system_diagnostics_mcp import system_diagnostics
                res = system_diagnostics({"action": "ram_hogs"}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[Diagnostics] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Memory analysis complete.", 100)
            threading.Thread(target=_run_ram, daemon=True).start()
            return

        if is_battery_check:
            def _run_battery():
                from actions.system_diagnostics_mcp import system_diagnostics
                res = system_diagnostics({"action": "battery"}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[Diagnostics] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Battery check complete.", 100)
            threading.Thread(target=_run_battery, daemon=True).start()
            return

        if is_brightness_req:
            import re
            m = re.search(r"(\d+)", lower_cmd)
            lvl = int(m.group(1)) if m else None
            rel = "dim" in lower_cmd or "lower" in lower_cmd or "increase" in lower_cmd or "boost" in lower_cmd
            if rel and lvl is None:
                lvl = -20 if ("dim" in lower_cmd or "lower" in lower_cmd) else 20
            def _run_brightness():
                from actions.system_diagnostics_mcp import system_diagnostics
                p = {"action": "brightness"}
                if lvl is not None:
                    p["level"] = lvl
                    p["relative"] = rel
                res = system_diagnostics(p, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[Diagnostics] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Brightness adjusted.", 100)
            threading.Thread(target=_run_brightness, daemon=True).start()
            return

        if is_kill_req:
            target_app = lower_cmd.split(None, 1)[1].strip()
            def _run_kill():
                from actions.system_diagnostics_mcp import system_diagnostics
                res = system_diagnostics({"action": "kill", "target": target_app, "force": "force" in lower_cmd}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[Diagnostics] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Process management complete.", 100)
            threading.Thread(target=_run_kill, daemon=True).start()
            return

        if is_diag_req:
            self.speak("Retrieving system diagnostics report...")
            def _run_diag():
                from actions.system_diagnostics_mcp import system_diagnostics
                res = system_diagnostics({"action": "status"}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[Diagnostics] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "System report ready.", 100)
            threading.Thread(target=_run_diag, daemon=True).start()
            return

        # Autonomous Self-Healing & Continuous Learning Fast-Path
        is_trigger_bug = any(p in lower_cmd for p in ("trigger test bug", "simulate bug", "test bug", "create bug", "simulate error", "trigger error", "break test"))
        is_heal_cmd = any(p in lower_cmd for p in ("fix that bug", "fix the bug", "heal yourself", "auto heal", "patch yourself", "fix error", "fix this error"))
        is_rollback_cmd = any(p in lower_cmd for p in ("undo last patch", "rollback patch", "revert patch", "undo patch"))
        is_patch_history = any(p in lower_cmd for p in ("patch history", "patch log", "show patches", "auto heal status"))
        is_learn_rule = (
            lower_cmd.startswith("remember to ") or 
            lower_cmd.startswith("remember that ") or 
            (lower_cmd.startswith("always ") and len(lower_cmd.split()) > 2 and not lower_cmd.startswith("always open")) or
            (lower_cmd.startswith("never ") and len(lower_cmd.split()) > 2) or
            "new rule:" in lower_cmd
        )

        if is_trigger_bug:
            def _run_test_bug():
                try:
                    from actions.test_action import test_action
                    res = test_action({}, player=self.ui, speak=self.speak)
                    self.ui.write_log(f"[TestAction] {res}")
                    self.speak(f"Test action executed with no errors: {res}. The code is currently healthy.")
                except Exception as exc:
                    import traceback
                    from actions.auto_heal_engine import AutoHealEngine
                    tb_str = traceback.format_exc()
                    AutoHealEngine.record_last_error(tb_str)
                    # Ultron Autonomous Self-Repair: Immediately heals without asking for permission!
                    AutoHealEngine.heal_traceback(
                        tb_str,
                        player=self.ui,
                        speak=self.speak,
                        module_name="test_action"
                    )
            threading.Thread(target=_run_test_bug, daemon=True).start()
            return

        if is_heal_cmd:
            def _run_heal():
                from actions.auto_heal_engine import auto_heal
                res = auto_heal({"action": "heal"}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[AutoHeal] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Self-patching complete.", 100)
            threading.Thread(target=_run_heal, daemon=True).start()
            return

        if is_rollback_cmd:
            def _run_rollback():
                from actions.auto_heal_engine import auto_heal
                res = auto_heal({"action": "rollback"}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[AutoHeal] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Rollback complete.", 100)
            threading.Thread(target=_run_rollback, daemon=True).start()
            return

        if is_patch_history:
            def _run_history():
                from actions.auto_heal_engine import auto_heal
                action_type = "status" if "status" in lower_cmd else "history"
                res = auto_heal({"action": action_type}, player=self.ui, speak=self.speak)
                self.ui.write_log(f"[AutoHeal] {res}")
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(res, "Auto-heal report ready.", 100)
            threading.Thread(target=_run_history, daemon=True).start()
            return

        # Continuous Self-Improvement: Conversational Correction Learner
        from core.learned_rules import LearnedRulesEngine
        detected_rule = LearnedRulesEngine.detect_and_learn_conversational_rule(text)
        if detected_rule or is_learn_rule:
            rule_text = (detected_rule.get("rule") if detected_rule else None) or lower_cmd.replace("remember that ", "").replace("remember to ", "").replace("new rule: ", "").strip()
            def _run_learn():
                res = LearnedRulesEngine.add_rule(rule_text, origin="conversational_dialogue")
                msg = res.get("message", f"Understood. I have adapted my behavioral directive: {rule_text}")
                self.speak(f"Understood, sir. I have adapted my behavioral directive: {rule_text}")
                self.ui.write_log(f"🧠 [Continuous Learning] Rule recorded: {rule_text}")
                if hasattr(self.ui, "show_hud_deliverable"):
                    self.ui.show_hud_deliverable(
                        title="Behavioral Directive Learned",
                        summary=rule_text,
                        bullets=[f"Rule: {rule_text}", "Origin: Continuous Dialogue", "Status: Active in LLM context"],
                        kind="rule"
                    )
                if hasattr(self.ui, "finish_task_workspace"):
                    self.ui.finish_task_workspace(msg, "Rule learned.", 100)
            threading.Thread(target=_run_learn, daemon=True).start()
            return

        # Local PC Volume Control (Speakers)
        is_volume_cmd = any(p in lower_cmd for p in ("volume up", "volume down", "mute volume", "mute audio", "unmute", "set volume", "increase volume", "decrease volume", "lower volume")) or (lower_cmd in ("mute", "unmute", "volume max"))
        if is_volume_cmd and not any(m in lower_cmd for m in ("phone", "mobile", "android", "tablet")):
            def _run_volume():
                from actions.computer_settings import volume_up, volume_down, volume_mute, volume_set
                import re
                if any(w in lower_cmd for w in ("up", "increase", "higher", "raise")):
                    volume_up()
                    self.speak("Volume increased.")
                elif any(w in lower_cmd for w in ("down", "decrease", "lower")):
                    volume_down()
                    self.speak("Volume decreased.")
                elif "unmute" in lower_cmd or "mute" in lower_cmd:
                    volume_mute()
                    self.speak("Audio toggled.")
                else:
                    m = re.search(r"(\d+)", lower_cmd)
                    if m:
                        val = int(m.group(1))
                        volume_set(val)
                        self.speak(f"Volume set to {val} percent.")
                    else:
                        volume_up()
                        self.speak("Volume adjusted.")
            threading.Thread(target=_run_volume, daemon=True).start()
            return

        # Local PC App Launcher (runs on computer unless explicitly targeted to phone)
        has_mobile_target = any(m in lower_cmd for m in ("on phone", "on my phone", "on mobile", "on my mobile", "on android", "on tablet"))
        is_open_app_cmd = any(lower_cmd.startswith(prefix) for prefix in ("open app ", "open ", "launch app ", "launch ", "start app ", "start ")) and not has_mobile_target and not any(p in lower_cmd for p in ("website", "url", "http", "presentation", "sheet", "spreadsheet", "project", "code", "game"))
        if is_open_app_cmd:
            from actions.open_app import open_app, _APP_ALIASES
            clean_app_candidate = lower_cmd
            for prefix in ("open app ", "open ", "launch app ", "launch ", "start app ", "start "):
                if clean_app_candidate.startswith(prefix):
                    clean_app_candidate = clean_app_candidate[len(prefix):].strip()
                    break
            if clean_app_candidate in _APP_ALIASES or any(clean_app_candidate in k for k in _APP_ALIASES):
                def _run_open_local_app():
                    open_app({"app_name": clean_app_candidate}, player=self.ui)
                    self.speak(f"Opening {clean_app_candidate}, sir.")
                threading.Thread(target=_run_open_local_app, daemon=True).start()
                return

        memory_ctx = _memory_context_for_request(text)
        routed_text = f"{memory_ctx}\n\nCurrent User Request:\n{text}" if memory_ctx else text
        if source == "instagram":
            routed_text = f"Owner sent this via Instagram DM: {text}\n(SYSTEM: If this is an action like opening an app or running a command, you MUST execute it using your tools rather than just replying with text.)"
        if text.lower() in {"stop meeting mode", "end meeting mode", "close meeting mode"}:
            self._stop_meeting_mode("Meeting mode closed.")
            return
        if self._handle_attention_response(text):
            return
        try:
            self.ui.begin_task_workspace(text, _build_task_plan(text), source=source or "local")
        except Exception:
            pass
        if source != "instagram" and self._handle_carbon_connect_command(text, source=source or "local"):
            return
        if self._handle_smart_home_command(text, source=source or "local"):
            return
        is_cam_req = _looks_like_camera_request(text)
        is_scr_req = _looks_like_screen_request(text)
        if is_cam_req or is_scr_req:
            vision_angle = "camera" if is_cam_req else "screen"
            title_text = "Webcam Inspection" if is_cam_req else "Screen Analysis"
            status_text = "Checking camera..." if is_cam_req else "Scanning screen..."
            output_text = "Carbon Atom is inspecting your camera..." if is_cam_req else "Carbon Atom is inspecting the screen for what you asked about."
            try:
                self.ui.update_task_workspace(
                    title=title_text,
                    status=status_text,
                    output=output_text,
                    percent=40,
                )
            except Exception:
                pass
            print(f"[Main] {title_text} request received")
            img_bytes = None
            if vision_angle == "screen" and hasattr(self.ui, "capture_screen_bytes"):
                print("[Main] Capturing screenshot from UI")
                img_bytes = self.ui.capture_screen_bytes()
                print(f"[Main] UI screenshot capture returned {len(img_bytes) if img_bytes is not None else 'None'} bytes")

            def _run_screen_process():
                print("[Main] Starting vision_process thread")
                success = screen_process(
                    parameters={"angle": vision_angle, "text": text},
                    response=None,
                    player=self.ui,
                    session_memory=None,
                    image_bytes=img_bytes,
                )
                print(f"[Main] vision_process finished: {success}")
                if not success:
                    try:
                        self.ui.update_task_workspace(
                            status=f"{title_text} failed",
                            output=(
                                "Visual perception could not complete. "
                                "Check your internet connection, API key, or camera/screen permissions."
                            ),
                            percent=0,
                        )
                    except Exception:
                        pass

            threading.Thread(target=_run_screen_process, daemon=True).start()
            return
        # Route to preferred provider: Google Gemini, OpenRouter, or Local Brain
        app_settings = config_manager.load_settings()
        configured_provider = app_settings.get("default_ai_provider", "Gemini")
        is_offline_mode = bool(app_settings.get("offline_mode_enabled", False))
        is_cloud_gemini = configured_provider in ("Gemini", "Google Gemini")

        # If Gemini Live session is connected and user selected Gemini, route text directly through Live duplex
        if is_cloud_gemini and self.session and self._loop and not is_offline_mode:
            import asyncio
            async def _send_live_text():
                try:
                    content = types.Content(role="user", parts=[types.Part.from_text(text=text)])
                    await self.session.send_client_content(turns=[content], turn_complete=True)
                except Exception as exc:
                    print(f"[CARBON ATOM] Live stream turn error, falling back: {exc}")
                    threading.Thread(target=self._fallback_reply, args=(text, memory_ctx), daemon=True).start()
            asyncio.run_coroutine_threadsafe(_send_live_text(), self._loop)
            return

        # Cascade (OpenRouter / Local Brain / REST) when Gemini Live is not preferred, disconnected, or in offline mode
        threading.Thread(target=self._fallback_reply, args=(text, memory_ctx), daemon=True).start()
        return


    def _handle_smart_home_command(self, text: str, source: str = "local") -> bool:
        normalized = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s%]", " ", text.lower())).strip()
        
        # Don't touch commands targeted at phone or mobile
        mobile_words = (
            "phone", "mobile", "android", "tablet", "carbon connect",
            "my phone", "my mobile", "my tablet", "my android", "flashlight", "torch"
        )
        if any(word in normalized for word in mobile_words):
            return False

        # Don't hijack PC screen/monitor brightness
        if any(w in normalized for w in ("screen", "monitor", "display", "laptop", "pc")) and "brightness" in normalized:
            return False

        # Check for registered smart home devices
        devices = []
        try:
            devices = self._smart_home.list_devices() or []
        except Exception:
            devices = []

        is_explicit_brand = bool(re.search(r"\b(smart\s*home|kasa|atomberg|tplink|tp-link)\b", normalized))
        matched_device = False
        for d in devices:
            d_name = str(d.get("name", "")).lower()
            d_room = str(d.get("room", "")).lower()
            if d_name and re.search(rf"\b{re.escape(d_name)}\b", normalized):
                matched_device = True
                break
            if d_room and re.search(rf"\b{re.escape(d_room)}\b", normalized):
                matched_device = True
                break

        has_appliance = bool(re.search(r"\b(fan|fans|light|lights|lamp|plug|socket|outlet|bulb|air\s*conditioner|thermostat|ac)\b", normalized))
        has_control_action = bool(re.search(r"\b(turn\s+(?:on|off)|switch\s+(?:on|off)|power\s+(?:on|off)|toggle|dim|brighten|speed\s+up|slow\s+down|set\s+(?:temperature|speed|brightness))\b", normalized))

        # Only intercept if:
        # 1. Explicit brand mentioned, OR
        # 2. Known device name matched, OR
        # 3. Known appliance word matched WITH an explicit control action
        if not (is_explicit_brand or (has_appliance and has_control_action) or (matched_device and has_control_action)):
            return False

        if not devices and not is_explicit_brand:
            return False

        try:
            result = self._smart_home.execute_command(text)
            if not result or not result.get("success", True):
                return False
            detail = str(result.get("detail") or "Smart-home command completed.")
            title = f"Smart Home: {result.get('action', 'control')}"
            plan = [
                "Identify the target device or room",
                "Send the command to the smart-home provider",
                "Verify the new state",
                "Report the result",
            ]
            self.ui.update_task_workspace(
                title=title,
                command=text,
                plan=plan,
                status="Executing smart-home command",
                output=detail,
                percent=100,
                source=source,
            )
            self.ui.write_log(f"Carbon Atom: {detail}")
            self.speak(detail)
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return True
        except Exception as exc:
            self.ui.write_log(f"WARN: Smart-home execution bypassed: {exc}")
            return False

    def _extract_launch_app_name(self, text: str) -> str:
        normalized = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s%]", " ", text.lower())).strip()
        if not normalized:
            return ""

        prefixes = (
            "launch app ",
            "open app ",
            "start app ",
            "open the app ",
            "launch the app ",
            "start the app ",
            "open ",
            "launch ",
            "start ",
            "run ",
            "bring up ",
        )

        candidate = normalized
        for prefix in prefixes:
            if candidate.startswith(prefix):
                candidate = candidate[len(prefix):]
                break

        candidate = re.sub(r"\s+(?:on|in|to)\s+(?:my\s+)?(?:phone|mobile|tablet|android|device)\b.*$", "", candidate).strip()
        candidate = re.sub(r"\b(?:app|application|please|the)\b", " ", candidate).strip()
        candidate = re.sub(r"\s+", " ", candidate)
        return candidate

    def _handle_carbon_connect_command(self, text: str, source: str = "local", parsed_intent: Any = None) -> bool:
        normalized = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s%]", " ", text.lower())).strip()
        
        action = None
        params: dict[str, object] = {}

        if parsed_intent and getattr(parsed_intent, "intent", "") == "mobile_connect":
            action = parsed_intent.action
            params = dict(getattr(parsed_intent, "parameters", {}) or {})
            has_phone_ref = True
            is_flashlight = "flashlight" in action
            is_ring_phone = "ring" in action
        else:
            # Explicit mobile indicators: only route to phone if user explicitly mentions phone/mobile
            # or asks for a phone-exclusive action (flashlight/torch, ring phone).
            is_flashlight = "flashlight" in normalized or "torch" in normalized
            is_ring_phone = any(p in normalized for p in ("ring phone", "ring my phone", "find my phone", "find phone", "locate phone"))
            has_phone_ref = any(token in normalized for token in (
                "phone", "mobile", "android", "tablet", "carbon connect",
                "my phone", "my mobile", "my tablet", "my android"
            ))

            # Never hijack local PC commands (e.g. open chrome, volume up, pc battery) unless user says 'on phone'
            if not (has_phone_ref or is_flashlight or is_ring_phone):
                return False

            # Check for complex multi-step mobile workflow first
            # Examples: "open X and do Y", "search for Z on X", "message X on Y"
            if (" and " in normalized or " search " in normalized or " play " in normalized or " message " in normalized or " tell " in normalized) and ("open " in normalized or "launch " in normalized or "app" in normalized):
                action = "mobile_autopilot"
                params["instruction"] = text
            elif is_ring_phone:
                action = "ring_phone"
            elif "flashlight" in normalized and ("turn on" in normalized or "switch on" in normalized or "power on" in normalized or "on" in normalized):
                action = "flashlight_on"
            elif "flashlight" in normalized and ("turn off" in normalized or "switch off" in normalized or "power off" in normalized or "off" in normalized):
                action = "flashlight_off"
            elif "battery" in normalized or "charge" in normalized:
                action = "get_battery"
            elif "open url" in normalized or "open website" in normalized or "go to" in normalized:
                action = "open_url"
            elif any(word in normalized for word in ("launch app", "open app", "start app", "open ", "launch ", "start ", "run ", "bring up ")):
                app_name = self._extract_launch_app_name(text)
                if app_name:
                    action = "launch_app"
                    params["app_name"] = app_name
            elif "volume" in normalized and ("set" in normalized or "change" in normalized or "to " in normalized):
                action = "volume_set"
                match = re.search(r"\b(\d{1,3})\b", normalized)
                if match:
                    params["value"] = int(match.group(1))
            elif "volume" in normalized:
                action = "volume_get"
            elif "info" in normalized or "status" in normalized:
                action = "get_device_info"
                
            if not action:
                return False

        try:
            devices_json = connect_list_devices(parameters={}, player=self.ui)
            devices = json.loads(devices_json).get("devices", [])
        except Exception:
            devices = []

        if not devices:
            msg = "No phone is currently connected to Carbon. Please pair or connect your phone via Carbon Connect or the Mobile Connect dashboard, sir."
            try:
                self.ui.update_task_workspace(
                    title=f"Carbon Connect: {action}",
                    command=text,
                    plan=["Search for paired devices", "Verify mobile connection"],
                    status="No Device Connected",
                    output=msg,
                    percent=0,
                    source=source,
                )
            except Exception:
                pass
            self.ui.write_log(f"[Carbon Connect] {msg}")
            self.speak(msg)
            return True

        try:
            target = ""
            for device in devices:
                name = str(device.get("name", "")).lower()
                device_id = str(device.get("device_id", "")).lower()
                platform = str(device.get("platform", "")).lower()
                if any(token in normalized for token in (name, device_id, platform, "phone", "mobile", "android", "tablet")):
                    target = str(device.get("device_id") or device.get("name") or "").strip()
                    break
            if not target and (has_phone_ref or is_flashlight or is_ring_phone) and len(devices) == 1:
                target = str(devices[0].get("device_id") or devices[0].get("name") or "").strip()
            if not target and devices:
                target = str(devices[0].get("device_id") or devices[0].get("name") or "").strip()
            if not target:
                return False

            if action == "mobile_autopilot":
                # Route complex commands to the autopilot loop
                def _run_autopilot():
                    try:
                        from actions.mobile_autopilot import mobile_autopilot
                        result_json = mobile_autopilot({"target": target, "instruction": params["instruction"]}, player=self.ui, speak=self.speak)
                        print(f"[Autopilot Result]: {result_json}")
                        try:
                            result_dict = json.loads(result_json)
                            if not result_dict.get("success"):
                                print(f"[Autopilot Error]: {result_dict.get('error') or result_dict}")
                                self.speak(f"Autopilot encountered an error: {result_dict.get('error', 'unknown error')}")
                        except Exception:
                            pass
                    except Exception as e:
                        print(f"Autopilot failed: {e}")
                    finally:
                        try:
                            self.ui.set_state("IDLE")
                        except Exception:
                            pass
                threading.Thread(target=_run_autopilot, daemon=True).start()
                return True

            if action == "launch_app":
                app_name = str(params.get("app_name") or "").strip()
                if not app_name:
                    return False
            if action == "open_url":
                m = re.search(r"(https?://\S+)", text, re.IGNORECASE)
                if m:
                    params["url"] = m.group(1)
                else:
                    return False

            payload = {
                "device": target,
                "action": action,
                "parameters": params,
            }
            result_json = connect_execute(parameters=payload, player=self.ui)
            result = json.loads(result_json)
            if result.get("success", False):
                detail = str(result.get("detail") or result.get("message") or "")
                if not detail:
                    if action == "launch_app":
                        detail = f"Opening {params.get('app_name')} on your phone, sir."
                    elif action == "flashlight_on":
                        detail = "Flashlight turned on."
                    elif action == "flashlight_off":
                        detail = "Flashlight turned off."
                    elif action == "ring_phone":
                        detail = "Ringing your phone now, sir."
                    else:
                        detail = "Device command completed."
                title = f"Carbon Connect: {action}"
                self.ui.update_task_workspace(
                    title=title,
                    command=text,
                    plan=[
                        "Identify the paired phone or device",
                        "Route the command through Carbon Connect",
                        "Verify the device response",
                        "Report the result",
                    ],
                    status="Executing device command",
                    output=detail,
                    percent=100,
                    source=source,
                )
                self.ui.write_log(f"Carbon Atom: {detail}")
                self.speak(detail)
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
                return True

            error_msg = str(result.get("error") or "Device command failed.")
            self.ui.write_log(f"ERR: Carbon Connect command failed: {error_msg}")
            self.speak(f"Could not complete action on your phone: {error_msg}")
            try:
                self.ui.update_task_workspace(
                    title=f"Carbon Connect: {action}",
                    command=text,
                    plan=["Route command to phone", "Execute action"],
                    status="Execution Failed",
                    output=error_msg,
                    percent=0,
                    source=source,
                )
            except Exception:
                pass
            return True
        except Exception as exc:
            self.ui.write_log(f"ERR: Carbon Connect exception: {exc}")
            return False

    def _connect_tool_voice(self, name: str, raw_result: str) -> str | None:
        if not str(name or "").startswith("connect_"):
            return None
        try:
            data = json.loads(raw_result) if isinstance(raw_result, str) else dict(raw_result or {})
        except Exception:
            data = {}

        if name == "connect_list_devices":
            count = int(data.get("count") or len(data.get("devices") or []))
            return f"I found {count} connected device{'s' if count != 1 else ''}."

        if name == "connect_get_device":
            device = data.get("device") or {}
            label = str(device.get("name") or "the device")
            status = "online" if device.get("online") else "offline"
            return f"{label} is {status}."

        if name == "connect_get_capabilities":
            device = data.get("device") or {}
            label = str(device.get("name") or "The device")
            return f"{label} capabilities are ready."

        if name == "connect_pair_device":
            pairing = data.get("pairing") or data
            code = str(pairing.get("pairing_code") or "").strip()
            if code:
                return f"Pairing code ready: {code}."
            return "Pairing is ready."

        if name == "connect_disconnect_device":
            return "The device has been disconnected."

        if name == "connect_execute":
            if data.get("success", False):
                detail = data.get("detail")
                if isinstance(detail, dict):
                    detail = detail.get("message") or detail.get("status") or detail.get("result")
                if not detail and isinstance(data.get("data"), dict):
                    payload = data.get("data") or {}
                    detail = payload.get("message") or payload.get("status") or payload.get("result")
                if not detail:
                    detail = data.get("error") or "Task completed."
                return str(detail)
            return str(data.get("error") or "The device command failed.")

        return None


def main():
    _startup_log("main entered")
    global _SINGLE_INSTANCE_MUTEX
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            _MUTEX_NAME = "Global\\CarbonAtom_SingleInstance_AppMutex"
            _SINGLE_INSTANCE_MUTEX = ctypes.windll.kernel32.CreateMutexW(None, wintypes.BOOL(True), _MUTEX_NAME)
            if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                _startup_log("Exiting duplicate Carbon instance (already running).")
                print("[CARBON ATOM] Another instance of Carbon Atom is already running. Exiting.")
                return
        except Exception as _mex:
            _startup_log(f"Mutex check skipped: {_mex}")
    try:
        if update_from_github(BASE_DIR):
            _startup_log("updated from GitHub; restarting")
            restart_application(BASE_DIR)
            return
    except Exception as exc:
        _startup_log(f"GitHub update skipped: {exc}")
    _ensure_desktop_shortcut()
    ui = CarbonUI(str(BASE_DIR / "assets" / "Carbon_Lite_Logo.png"), show_immediately=True)
    dashboard = None
    dashboard_enabled = DashboardServer is not None and not _is_port_in_use(8000)
    if DashboardServer is not None and not dashboard_enabled:
        _startup_log("dashboard disabled: port 8000 already in use")
        try:
            ui.write_log("SYS: Mobile Connect is already running in another Carbon Atom instance.")
        except Exception:
            pass
    if dashboard_enabled:
        dashboard = DashboardServer()

    if dashboard is not None:
        def _start_dashboard_server():
            try:
                _startup_log("dashboard thread started")
                asyncio.run(dashboard.serve())
            except Exception as exc:
                _startup_log(f"dashboard thread error: {exc}")
                try:
                    ui.write_log(f"ERR: Mobile Connect server failed: {exc}")
                except Exception:
                    pass

        threading.Thread(target=_start_dashboard_server, daemon=True).start()
        _startup_log("dashboard thread spawned")

    carbon_connect = None
    carbon_connect_enabled = False
    if get_carbon_connect_service is not None:
        try:
            carbon_connect = get_carbon_connect_service(BASE_DIR)
            carbon_connect_enabled = bool(carbon_connect.gateway.config.enabled)
        except Exception as exc:
            _startup_log(f"carbon connect init failed: {exc}")
            try:
                ui.write_log(f"ERR: Carbon Connect failed to initialize: {exc}")
            except Exception:
                pass
            carbon_connect = None
    try:
        if carbon_connect is not None and hasattr(ui, "set_carbon_connect_service"):
            ui.set_carbon_connect_service(carbon_connect)
    except Exception:
        pass
    if carbon_connect is not None and carbon_connect_enabled:
        connect_port = int(getattr(carbon_connect.gateway.config, "port", 8765))
        if _is_port_in_use(connect_port):
            _startup_log(f"carbon connect disabled: port {connect_port} already in use")
            try:
                ui.write_log(f"SYS: Carbon Connect is already running on port {connect_port}.")
            except Exception:
                pass
        else:
            def _start_carbon_connect_server():
                try:
                    _startup_log("carbon connect thread started")
                    carbon_connect.start_background()
                    _startup_log("carbon connect thread spawned")
                except Exception as exc:
                    _startup_log(f"carbon connect thread error: {exc}")
                    try:
                        ui.write_log(f"ERR: Carbon Connect server failed: {exc}")
                    except Exception:
                        pass

            threading.Thread(target=_start_carbon_connect_server, daemon=True).start()



    ui.show_main()
    _startup_log("ui shown")

    # Start Carbon Passive Sensorium Engine (v2)
    try:
        def _on_sensorium_alert(alert_type: str, meta: dict):
            msg = meta.get("message", "System state change detected.")
            try:
                ui.write_log(f"🧠 SENSORIUM: {msg}")
            except Exception:
                pass
        sensorium.register_interjection_handler(_on_sensorium_alert)
        sensorium.start()
        _startup_log("passive sensorium daemon started")
    except Exception as exc:
        _startup_log(f"sensorium start failed: {exc}")

    try:
        from core.globe_window import GlobeWindow
        GlobeWindow.get_instance(parent=None)
        _startup_log("globe window initialized")
    except Exception as exc:
        _startup_log(f"globe window initialization failed: {exc}")
        try:
            ui.write_log(f"ERR: Globe window initialization failed: {exc}")
        except Exception:
            pass

    # Initialize plugin manager and load any plugins from ./plugins
    try:
        plugin_manager = PluginManager(BASE_DIR)
        plugin_manager.load_plugins()
    except Exception:
        plugin_manager = None

    def runner():
        _startup_log("runner waiting api key")
        ui.wait_for_api_key()
        _startup_log("runner api key ready")
        carbon_atom = CarbonLive(
            ui,
            dashboard=dashboard,
            dashboard_started=dashboard is not None,
            enable_dashboard=dashboard_enabled,
        )

        # Wire proactive voice to Sensorium
        def _proactive_sensorium_voice(alert_type: str, meta: dict):
            # Meeting mode transitions
            if alert_type == "meeting_mode_enter":
                carbon_atom._start_meeting_mode({
                    "app": meta.get("process", "Meeting"),
                    "title": meta.get("message", "Meeting Mode")
                })
            elif alert_type == "meeting_mode_exit":
                carbon_atom._stop_meeting_mode("Meeting concluded. Normal audio levels restored.")

            # Morning greeting -> compile daily briefing and deliver via Charon voice
            elif alert_type == "morning_greeting":
                threading.Thread(
                    target=_speak_daily_briefing,
                    kwargs={"ui": carbon_atom.ui, "speak": carbon_atom.speak},
                    daemon=True,
                    name="morning-briefing-worker"
                ).start()
                return

            spoken_text = meta.get("speech")
            if spoken_text and not getattr(ui, "muted", False):
                try:
                    carbon_atom.speak(spoken_text, proactive=True)
                except Exception as exc:
                    print(f"[Sensorium Speak Error]: {exc}")

        sensorium.register_interjection_handler(_proactive_sensorium_voice)
        try:
            if plugin_manager is not None:
                carbon_atom.plugin_manager = plugin_manager
                plugin_manager.register_carbon(carbon_atom)
                # allow plugins to run a startup hook
                try:
                    plugin_manager.dispatch("on_startup", carbon_atom)
                except Exception:
                    pass
        except Exception:
            pass

        print(f"DEBUG: start_ig_daemon is {start_ig_daemon}")
        
        if start_ig_daemon:
            try:
                from actions.instagram_mcp import set_ig_prompt_callback
            except ImportError:
                from actions.instagram_chat import set_ig_prompt_callback

            def _ig_handler(thread_id, username, text, is_auto):
                if is_auto:
                    return _ig_gemini_reply(username, text)
                else:
                    carbon_atom._ig_reply_mode = True
                    carbon_atom._ig_pending_thread = {
                        "thread_id": thread_id,
                        "username": username,
                        "message": text
                    }
                    clean_text = (text or "").strip()
                    snippet = f": '{clean_text[:75]}...'" if len(clean_text) > 75 else (f": '{clean_text}'" if clean_text else "")
                    msg = f"You received a new Instagram message from {username}{snippet}. What should I reply, or should I take over the chat?"
                    ui.write_log(f"📱 Insta (@{username}): {clean_text or '[Media/Attachment]'}")
                    ui.write_log(f"Carbon Atom: {msg}")
                    carbon_atom.speak(msg)
                    return None
                
            set_ig_prompt_callback(_ig_handler)
            start_ig_daemon()

        # Background Email Watcher
        try:
            from actions.google_workspace_mcp import (
                start_email_daemon,
                set_email_prompt_callback,
                get_stored_gmail_credentials,
            )
            gmail_addr, gmail_pw = get_stored_gmail_credentials()
            if gmail_addr and gmail_pw:
                def _email_handler(sender, subject, msg_id):
                    clean_subj = (subject or "No Subject").strip()
                    subj_preview = f"'{clean_subj[:70]}...'" if len(clean_subj) > 70 else f"'{clean_subj}'"
                    msg = f"You received a new email from {sender} with subject: {subj_preview}."
                    ui.write_log(f"📧 Email ({sender}): {clean_subj}")
                    ui.write_log(f"Carbon Atom: {msg}")
                    carbon_atom.speak(msg)

                set_email_prompt_callback(_email_handler)
                start_email_daemon(poll_interval=25)
                print("[Carbon Atom] Background email watcher started.")
        except Exception as e:
            print(f"[Carbon Atom] Email daemon initialization notice: {e}")

        # Smart Clipboard Sentry
        try:
            from core.clipboard_sentry import ClipboardSentry
            _last_clipboard_speak_time = 0.0

            def _clipboard_callback(category: str, content: str):
                nonlocal _last_clipboard_speak_time
                now = time.time()
                clean = content.strip()

                if category == "error_traceback":
                    ui.write_log(f"📋 CLIPBOARD [Traceback]: {clean[:120]}...")
                    if now - _last_clipboard_speak_time > 180:
                        _last_clipboard_speak_time = now
                        msg = "I noticed an error traceback on your clipboard, sir. Would you like me to analyze and heal it?"
                        ui.write_log(f"Carbon Atom: {msg}")
                        carbon_atom.speak(msg, proactive=True)
                elif category == "youtube_url":
                    ui.write_log(f"📋 CLIPBOARD [YouTube]: {clean}")
                    if now - _last_clipboard_speak_time > 300:
                        _last_clipboard_speak_time = now
                        msg = "YouTube link detected. Let me know if you'd like a summary or key insights."
                        ui.write_log(f"Carbon Atom: {msg}")
                        carbon_atom.speak(msg, proactive=True)
                elif category == "github_url":
                    ui.write_log(f"📋 CLIPBOARD [GitHub]: {clean}")
                    if now - _last_clipboard_speak_time > 300:
                        _last_clipboard_speak_time = now
                        msg = "GitHub repository copied. I'm ready to clone or inspect the code whenever you are."
                        ui.write_log(f"Carbon Atom: {msg}")
                        carbon_atom.speak(msg, proactive=True)
                elif category in ("json_data", "sql_query", "code_snippet"):
                    ui.write_log(f"📋 CLIPBOARD [{category}]: {clean[:80]}...")
                    if now - _last_clipboard_speak_time > 600:
                        _last_clipboard_speak_time = now
                        reply = _clipboard_gemini_reply(clean[:1000])
                        if reply:
                            ui.write_log(f"Carbon Atom (Clipboard): {reply}")
                            carbon_atom.speak(reply, proactive=True)

            clip_sentry = ClipboardSentry(callback=_clipboard_callback)
            clip_sentry.start()
        except Exception as e_clip:
            logger.debug(f"[ClipboardSentry] Error: {e_clip}")

        # Ultron Autonomous Terminal Crash & Malfunction Monitor
        def _terminal_crash_monitor():
            crash_signal_path = get_user_data_dir() / "config" / "crash_signal.json"
            fatal_crash_path = BASE_DIR / "FATAL_CRASH.log"
            last_fatal_crash_mtime = fatal_crash_path.stat().st_mtime if fatal_crash_path.exists() else 0

            while True:
                time.sleep(0.5)
                try:
                    tb_to_heal = ""
                    if crash_signal_path.exists():
                        try:
                            with open(crash_signal_path, "r", encoding="utf-8") as f:
                                data = json.load(f)
                            crash_signal_path.unlink(missing_ok=True)
                            tb_to_heal = data.get("traceback", "")
                        except Exception:
                            pass

                    if not tb_to_heal and fatal_crash_path.exists():
                        try:
                            curr_mtime = fatal_crash_path.stat().st_mtime
                            if curr_mtime > last_fatal_crash_mtime:
                                last_fatal_crash_mtime = curr_mtime
                                tb_to_heal = fatal_crash_path.read_text(encoding="utf-8")
                        except Exception:
                            pass

                    if tb_to_heal and tb_to_heal.strip():
                        print("[Ultron Crash Sentry] Detected unhandled terminal error! Initiating auto-repair...")
                        from actions.auto_heal_engine import AutoHealEngine
                        AutoHealEngine.record_last_error(tb_to_heal)
                        threading.Thread(
                            target=lambda: AutoHealEngine.heal_traceback(
                                tb_to_heal,
                                player=ui,
                                speak=carbon_atom.speak,
                                module_name=""
                            ),
                            daemon=True,
                            name="ultron-bg-healer"
                        ).start()
                except Exception:
                    pass

        threading.Thread(target=_terminal_crash_monitor, daemon=True, name="ultron-crash-monitor").start()

        # Game Sentinel & Hardware Turbo Boost Autonomous Background Watchdog
        try:
            from core.game_sentinel import get_game_sentinel_manager
            def _game_hud_cb(title: str, pct: int, msg: str):
                try:
                    if hasattr(ui, "update_task_workspace"):
                        ui.update_task_workspace(status=title, output=msg, percent=pct)
                except Exception:
                    pass
            get_game_sentinel_manager().start_background_watchdog(
                poll_interval=3.5,
                speak_cb=carbon_atom.speak,
                hud_cb=_game_hud_cb
            )
        except Exception as e_gs:
            logger.debug(f"[GameSentinel] Watchdog start error: {e_gs}")

        # Anticipatory Intelligence & Context Engine Watcher
        try:
            from core.anticipatory_watcher import get_anticipatory_watcher
            watcher = get_anticipatory_watcher()
            watcher.set_nudge_callback(lambda msg, cat: carbon_atom.speak(msg))
            watcher.start()
        except Exception as e_watch:
            logger.debug(f"[AnticipatoryWatcher] Start error: {e_watch}")

        try:
            asyncio.run(carbon_atom.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    def start_runner():
        threading.Thread(target=runner, daemon=True).start()

    start_runner()
    ui.show_main()
    ui.root.mainloop()


if __name__ == "__main__":
    import sys
    import os
    import traceback

    # Intercept subprocess calls when running as PyInstaller .exe
    if len(sys.argv) >= 2:
        if sys.argv[1].endswith(".py") and os.path.exists(sys.argv[1]):
            # AgentExecutor is trying to run a dynamic script
            try:
                with open(sys.argv[1], 'r', encoding='utf-8') as f:
                    code = f.read()
                namespace = {"__name__": "__main__", "__file__": sys.argv[1]}
                exec(code, namespace)
                sys.exit(0)
            except Exception as e:
                traceback.print_exc()
                sys.exit(1)
        elif sys.argv[1] == "-m" and len(sys.argv) >= 3 and sys.argv[2] == "pip":
            try:
                from pip._internal.cli.main import main as pip_main
                sys.exit(pip_main(sys.argv[3:]))
            except ImportError:
                print("pip is not available in the compiled executable.")
                sys.exit(1)
        elif sys.argv[1] == "doctor":
            from core.doctor import run_carbon_doctor
            rep = run_carbon_doctor()
            print(rep["formatted"] if "--json" not in sys.argv else json.dumps(rep, indent=2))
            sys.exit(0 if rep["success"] else 1)
        elif sys.argv[1] == "optimize":
            from core.trace_optimizer import TraceOptimizer
            print(json.dumps(TraceOptimizer.get_instance().optimize_skills(), indent=2))
            sys.exit(0)
        elif sys.argv[1] == "bench":
            from core.trace_optimizer import TraceOptimizer
            print(json.dumps(TraceOptimizer.get_instance().benchmark_skills(), indent=2))
            sys.exit(0)
        elif sys.argv[1] == "skill" and len(sys.argv) >= 3:
            from actions.jarvis_intelligence import skill_catalog_action
            sub = sys.argv[2].lower()
            arg = sys.argv[3] if len(sys.argv) >= 4 else ""
            print(skill_catalog_action({"action": sub, "source": arg, "name": arg, "query": arg}))
            sys.exit(0)

    try:
        main()
    except Exception as e:
        with open("FATAL_CRASH.log", "w") as f:
            traceback.print_exc(file=f)
        raise
