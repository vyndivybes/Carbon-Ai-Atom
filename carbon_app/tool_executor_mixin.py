from carbon_app.runtime_deps import (get_user_data_dir, Any, Optional, os, undo_stack, audio_devices, EchoGuard, PushToTalk, config_manager, search_memory, core, sensorium, protocols, local_brain, asyncio, threading, json, re, shutil, socket, subprocess, sys, time, traceback, pyperclip, Path, sd, genai, types, CarbonUI, load_memory, update_memory, format_memory_for_prompt, should_extract_memory, extract_memory, auto_learn_interaction, file_processor, flight_finder, open_app, weather_action, send_message, reminder, computer_settings, screen_process, MeetingAssistant, youtube_video, desktop_control, browser_control, file_controller, create_presentation, create_spreadsheet, word_document, create_pdf, connect_list_devices, connect_get_device, connect_get_capabilities, connect_execute, connect_pair_device, connect_disconnect_device, web_search_action, computer_control, game_updater, AttentionMonitor, speak_native, stop_native_speech, handle_call_action, read_event_preview, set_speech_sink, openrouter_client, workspace_store, SmartHomeService, PluginManager, restart_application, update_from_github, get_base_dir, BASE_DIR, API_CONFIG_PATH, PROMPT_PATH, STARTUP_LOG, LIVE_MODEL, CHANNELS, SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE, CHUNK_SIZE, LIVE_CONNECT_TIMEOUT, _SINGLE_INSTANCE_MUTEX, _get_api_key, _is_port_in_use, _startup_log, _ensure_desktop_shortcut)
from carbon_app.routing_helpers import (_load_system_prompt, _extract_gemini_text, _gemini_text_reply, _ig_gemini_reply, _clipboard_gemini_reply, _looks_like_code_request, _looks_like_website_request, _looks_like_presentation_request, _looks_like_spreadsheet_request, _extract_skill_creation_goal, _is_gemini_limit_error, _looks_like_camera_request, _looks_like_screen_request, _looks_like_daily_briefing_request, _wakeword_detected, _build_task_plan, _last_memory_input, _update_memory_async, _memory_context_for_request)
from carbon_app.tool_declarations import TOOL_DECLARATIONS

class CarbonToolExecutorMixin:
    def _execute_tool_sync(self, name: str, args: dict, call_id: str = "call_local") -> str:
        class LocalFC:
            def __init__(self, n, a, cid):
                self.name = n
                self.args = a
                self.id = cid
                self.silent_completion = True

        fc = LocalFC(name, args, call_id)
        if self._loop and self._loop.is_running():
            try:
                future = asyncio.run_coroutine_threadsafe(self._execute_tool(fc), self._loop)
                fr = future.result(timeout=60)
                res_obj = getattr(fr, "response", {})
                return res_obj.get("result", str(res_obj))
            except Exception as e:
                return f"Tool execution failed: {e}"
        else:
            try:
                fr = asyncio.run(self._execute_tool(fc))
                res_obj = getattr(fr, "response", {})
                return res_obj.get("result", str(res_obj))
            except Exception as e:
                return f"Tool execution failed: {e}"

    def _fallback_reply(self, text: str, memory_ctx: str = ""):
        try:
            self.ui.set_state("THINKING")
            try:
                self.ui.update_task_workspace(
                    status="Thinking",
                    output="Carbon Atom is drafting a direct reply.",
                    percent=35,
                )
            except Exception:
                pass
            reply = ""
            gemini_first = not self._use_openrouter_first
            request_text = f"{memory_ctx}\n\nCurrent User Request:\n{text}" if memory_ctx else text

            app_settings = config_manager.load_settings()
            configured_provider = app_settings.get("default_ai_provider", "Gemini")
            local_model_target = app_settings.get("local_ai_model", "qwen2.5:3b")
            is_offline_mode = app_settings.get("offline_mode_enabled", False)

            is_cloud_gemini = configured_provider in ("Gemini", "Google Gemini")
            is_cloud_openrouter = configured_provider == "OpenRouter"

            # 1. If user explicitly selected Google Gemini, run Gemini FIRST
            if is_cloud_gemini and not is_offline_mode:
                try:
                    self.ui.update_task_workspace(
                        status="Thinking (Gemini)",
                        output="Processing on Google Gemini...",
                        percent=50,
                    )
                    reply = _gemini_text_reply(request_text)
                    print("[CARBON ATOM] 🌐 Google Gemini answered successfully!")
                except Exception as e_gem:
                    print(f"[CARBON ATOM] ⚠️ Gemini failed: {e_gem}")
                    if _is_gemini_limit_error(e_gem):
                        self._use_openrouter_first = True

            # 2. If user explicitly selected OpenRouter, run OpenRouter FIRST
            elif is_cloud_openrouter and not is_offline_mode:
                try:
                    self.ui.update_task_workspace(
                        status="Thinking (OpenRouter)",
                        output="Processing on OpenRouter...",
                        percent=50,
                    )
                    reply = openrouter_client.chat(
                        request_text,
                        system=(
                            "You are Carbon Atom, a concise, helpful desktop assistant. "
                            "Reply naturally and briefly. Do not mention internal implementation details."
                        ),
                    )
                    print("[CARBON ATOM] 🌐 OpenRouter answered successfully!")
                except PermissionError as e_key:
                    print(f"[CARBON ATOM] ⚠️ OpenRouter key error: {e_key}")
                    reply = "Sir, your OpenRouter API key is missing or invalid. Please configure your key in Settings."
                except Exception as e_or:
                    print(f"[CARBON ATOM] ⚠️ OpenRouter failed: {e_or}")
                    err_s = str(e_or)
                    if "API key is missing" in err_s or "401" in err_s:
                        reply = "Sir, please add your OpenRouter API key in Settings to use OpenRouter."
                    else:
                        reply = ""

            # 3. If user explicitly configured Local AI, is in Offline Mode, or cloud provider failed: run Local Brain
            if not reply and (configured_provider == "Local" or is_offline_mode or not (is_cloud_gemini or is_cloud_openrouter)) and local_brain.is_available():
                try:
                    self.ui.update_task_workspace(
                        status="Thinking (Local AI)",
                        output=f"Processing on local model ({local_model_target})...",
                        percent=50,
                    )
                    prompt_txt = ""
                    try:
                        if PROMPT_PATH.exists():
                            prompt_txt = PROMPT_PATH.read_text(encoding="utf-8").strip()
                    except Exception:
                        pass
                    if not prompt_txt:
                        prompt_txt = "You are Carbon Atom, the autonomous desktop operating system."

                    system_prompt = (
                        f"{prompt_txt}\n\n"
                        "CRITICAL OPERATING SYSTEM DIRECTIVE:\n"
                        "- You have FULL DIRECT ACCESS and authority over this Windows PC via your tools.\n"
                        "- NEVER state that you are a text-based AI, that you cannot perform automations, or that you lack real-time access.\n"
                        "- Whenever the user requests an action (opening an app, changing volume, setting a reminder, running a protocol, organizing files, searching, etc.), ALWAYS call the corresponding tool.\n"
                        "- Keep responses concise, direct, and conversational."
                    )

                    messages = [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": request_text}
                    ]

                    res = local_brain.chat_complete(
                        messages,
                        model=local_model_target,
                        tools=TOOL_DECLARATIONS,
                        focus_core=True
                    )
                    msg = res.get("choices", [{}])[0].get("message", {})
                    tool_calls = msg.get("tool_calls")
                    if tool_calls:
                        for tc in tool_calls:
                            call_id = tc.get("id", "call_local")
                            fn_info = tc.get("function", {})
                            fn_name = fn_info.get("name")
                            fn_args_raw = fn_info.get("arguments", {})
                            if isinstance(fn_args_raw, str):
                                try:
                                    fn_args = json.loads(fn_args_raw)
                                except Exception:
                                    fn_args = {}
                            else:
                                fn_args = fn_args_raw or {}

                            print(f"[CARBON ATOM] 🔒 Local Brain executing tool: {fn_name}({fn_args})")
                            self.ui.update_task_workspace(
                                status=f"Executing {fn_name}",
                                output=f"Running action: {fn_name} on local machine...",
                                percent=75,
                            )
                            tool_result = self._execute_tool_sync(fn_name, fn_args, call_id)

                            messages.append(msg)
                            messages.append({
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": fn_name,
                                "content": str(tool_result)
                            })
                            try:
                                followup_res = local_brain.chat_complete(
                                    messages,
                                    model=local_model_target,
                                    temperature=0.3
                                )
                                followup_reply = followup_res.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                                if followup_reply:
                                    reply = followup_reply
                            except Exception as e_fu:
                                print(f"[CARBON ATOM] ⚠️ Local Brain follow-up failed: {e_fu}")
                                reply = str(tool_result) if tool_result else f"{fn_name.replace('_', ' ').capitalize()} completed."
                    else:
                        reply = msg.get("content", "").strip()
                    print(f"[CARBON ATOM] 🔒 Local Brain ({local_model_target}) answered successfully!")
                except Exception as e_loc:
                    print(f"[CARBON ATOM] ⚠️ Local Brain failed: {e_loc}")

            # 4. Fallback cascading: if primary cloud choice failed, try secondary cloud choice
            if not reply and not is_offline_mode:
                if is_cloud_gemini and self._use_openrouter_first:
                    try:
                        reply = openrouter_client.chat(request_text)
                    except Exception:
                        pass
                elif is_cloud_openrouter:
                    try:
                        reply = _gemini_text_reply(request_text)
                    except Exception:
                        pass

            # 4. Ultimate offline safety net: Local Brain fallback
            if not reply and local_brain.is_available():
                try:
                    res = local_brain.chat_complete([
                        {"role": "system", "content": "You are Carbon Atom, the autonomous desktop operating system. You control this PC. Never claim you cannot do automations."},
                        {"role": "user", "content": request_text}
                    ], model=local_model_target, tools=TOOL_DECLARATIONS, focus_core=True)
                    msg_net = res.get("choices", [{}])[0].get("message", {})
                    tc_net = msg_net.get("tool_calls")
                    if tc_net:
                        call_id = tc_net[0].get("id", "call_local")
                        fn_name = tc_net[0].get("function", {}).get("name")
                        fn_args_raw = tc_net[0].get("function", {}).get("arguments", {})
                        if isinstance(fn_args_raw, str):
                            try:
                                fn_args = json.loads(fn_args_raw)
                            except Exception:
                                fn_args = {}
                        else:
                            fn_args = fn_args_raw or {}
                        reply = self._execute_tool_sync(fn_name, fn_args, call_id)
                    else:
                        reply = msg_net.get("content", "").strip()
                    print(f"[CARBON ATOM] 🔒 Local Brain offline safety net answered ({local_model_target})!")
                except Exception as e_net:
                    print(f"[CARBON ATOM] ⚠️ Offline Local Brain fallback failed: {e_net}")
            reply = (reply or "").strip()
            if not reply:
                if is_cloud_openrouter:
                    reply = "Sir, I couldn't reach OpenRouter right now. Please check your OpenRouter API key and internet connection."
                elif is_offline_mode or configured_provider == "Local":
                    reply = "I'm unable to reach the local AI engine. Please ensure Ollama is running."
                else:
                    reply = "I’m ready, sir."
            self.ui.write_log(f"Carbon Atom: {reply}")
            if not getattr(self.ui, "muted", False):
                self.speak(reply, proactive=True)
            try:
                self.ui.finish_task_workspace(reply, "Reply delivered.", 100)
            except Exception:
                pass
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
        except Exception as e:
            msg = f"Fallback reply failed: {e}"
            print(f"[CARBON ATOM] ⚠️ {msg}")
            self.ui.write_log(f"ERR: {msg}")
            try:
                self.ui.finish_task_workspace(msg, "Reply failed.", 100)
            except Exception:
                pass
            if not self.ui.muted:
                self.ui.set_state("LISTENING")

    def _forge_skill(self, goal: str, skill_name: str | None = None) -> str:
        from core.skill_forge import SkillForge

        try:
            result = SkillForge.forge_skill(goal=goal, skill_name=skill_name)
            message = str(result.get("message") or result.get("error") or "Skill creation failed.")
        except Exception as exc:
            result = {"success": False}
            message = f"Skill creation failed: {exc}"
        if result.get("success"):
            feature_name = str(result.get("name") or skill_name or "new feature")
            description = str(result.get("description") or "")
            announcement = f"I created and activated the feature '{feature_name}'."
            if description:
                announcement += f" {description}"
            announcement += f" I created it for this goal: {goal}."

            # Immediately execute the newly forged skill to satisfy the user's goal
            execution_output = ""
            try:
                from core.dynamic_registry import DynamicToolRegistry
                if DynamicToolRegistry.has_tool(feature_name):
                    run_res = DynamicToolRegistry.execute_sync(feature_name, {"query": goal, "goal": goal, "input": goal})
                    if run_res:
                        if isinstance(run_res, dict):
                            execution_output = str(run_res.get("summary") or run_res.get("output") or run_res.get("text") or run_res).strip()
                        else:
                            execution_output = str(run_res).strip()
            except Exception as e_run:
                execution_output = f"(Execution note: {e_run})"

            try:
                self.ui.show_hud_deliverable(
                    title=f"Evolution: {feature_name}",
                    summary=execution_output or announcement,
                    kind="result",
                )
            except Exception:
                pass
            try:
                self.ui.write_log(f"Carbon Atom: {announcement}")
                if execution_output:
                    self.ui.write_log(f"Result:\n{execution_output}")
            except Exception:
                pass
            self.speak(announcement)
        else:
            try:
                self.ui.write_log(f"ERR: {message}")
            except Exception:
                pass
            self.speak(message)
        return message

    def _run_confirmed_skill(self, skill_name: str, arguments: dict) -> str:
        from core.dynamic_registry import DynamicToolRegistry

        result = DynamicToolRegistry.execute_sync(skill_name, arguments or {})
        message = str(result)
        try:
            self.ui.show_content(f"Skill: {skill_name}", message)
            self.ui.write_log(f"SYS: Skill '{skill_name}' completed.")
        except Exception:
            pass
        return message

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        loc_ctx = ""
        try:
            from core.device_location import get_device_city
            dev_city = get_device_city(default="")
            if dev_city and dev_city != "Local Area":
                loc_ctx = (
                    f"[DEVICE PHYSICAL LOCATION]\n"
                    f"Current device location: {dev_city}\n"
                    f"Use this location for local weather, time zone, and neighborhood context.\n\n"
                )
        except Exception:
            pass

        parts = [time_ctx]
        if loc_ctx:
            parts.append(loc_ctx)

        # Ambient Live Sensory Context Injection
        try:
            from core.sensorium import get_sensorium
            sensor_snap = get_sensorium().get_snapshot()
            curr_win = sensor_snap.get("current_window", {})
            curr_title = curr_win.get("title", "")
            curr_proc = sensor_snap.get("current_process", "")
            dwell_mins = round(sensor_snap.get("dwell_seconds", 0) / 60.0, 1)
            batt_pct = sensor_snap.get("battery_percent")
            power_plugged = sensor_snap.get("power_plugged")

            telemetry_lines = ["[REAL-TIME SENSORY & SITUATIONAL AWARENESS]"]
            if curr_title or curr_proc:
                telemetry_lines.append(f"Active Window: '{curr_title}' (Process: {curr_proc}, Active Dwell: {dwell_mins}m)")
            if batt_pct is not None:
                power_status = "Plugged in (AC)" if power_plugged else "On Battery"
                telemetry_lines.append(f"Battery: {batt_pct}% ({power_status})")
            telemetry_lines.append(
                "You have continuous ambient awareness of what the user is working on. "
                "Use this context naturally without stating 'according to my sensors'."
            )
            parts.append("\n".join(telemetry_lines) + "\n")
        except Exception:
            pass

        if mem_str:
            parts.append(mem_str)
        parts.append(sys_prompt)
        parts.append(
            "Wake-word mode: if the microphone is muted, still listen for the words 'Carbon Atom', 'hey', 'hi', and 'hello'. "
            "When you hear one of these activation cues, keep the session friendly and concise, "
            "and wait for the user's next command. "
            "IMPORTANT: Do NOT speak an unprompted generic greeting (like 'Thank you, how can I help you?') upon connecting. "
            "Remain completely silent until the user speaks to you or asks a question."
        )
        parts.append(
            "CRITICAL PROTOCOL FOR SYSTEM ANNOUNCEMENTS & DIRECT SPEECH: "
            "When given an input asking you to deliver or speak an update, briefing, announcement, or direct speech to the user, "
            "you MUST deliver the provided message aloud to the user in your natural Charon voice immediately and faithfully. "
            "Never reply with 'Thank you for the briefing', never acknowledge the prompt, never add conversational filler like 'Okay, I got it', "
            "and do not call tools unless explicitly needed. Speak the update directly to the user as their AI assistant Carbon Atom."
        )

        tool_declarations = list(TOOL_DECLARATIONS)
        declared_names = {tool.get("name") for tool in tool_declarations}
        try:
            from core.dynamic_registry import DynamicToolRegistry
            for declaration in DynamicToolRegistry.get_tool_declarations():
                if declaration.get("name") not in declared_names:
                    tool_declarations.append(declaration)
                    declared_names.add(declaration.get("name"))
        except Exception as exc:
            print(f"[SkillRegistry] Dynamic tools unavailable: {exc}")

        # Universal MCP Tool Dynamic Exposure
        try:
            from core.mcp_manager import UniversalMCPManager
            UniversalMCPManager.get_instance().load_servers()
            for mcp_tool in UniversalMCPManager.get_instance().get_all_tool_declarations():
                if mcp_tool.get("name") not in declared_names:
                    tool_declarations.append(mcp_tool)
                    declared_names.add(mcp_tool.get("name"))
        except Exception as exc:
            print(f"[MCPRegistry] MCP tools unavailable: {exc}")


        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": tool_declarations}],
            session_resumption=types.SessionResumptionConfig(handle=getattr(self, '_resume_handle', None)),
            thinking_config=types.ThinkingConfig(thinking_budget=0),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name="Charon"
                    )
                )
            ),
        )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        self._in_live_tool = True
        name = fc.name
        args = dict(fc.args or {})

        print(f"[CARBON ATOM] 🔧 {name}  {args}")
        self.ui.set_state("THINKING")

        # Trigger Carbon Right Wing: Live Operations & Sources Telemetry
        tool_title = name.replace("_", " ").title()
        brief_query = (
            args.get("query")
            or args.get("description")
            or args.get("topic")
            or args.get("prompt")
            or args.get("title")
            or args.get("action")
            or ""
        )
        sources = []
        if "url" in args:
            sources.append(args["url"])
        if "file_path" in args:
            sources.append(Path(args["file_path"]).name)
        elif "path" in args:
            sources.append(Path(args["path"]).name)
        elif "query" in args and name in ("web_search", "flight_finder", "youtube_video"):
            sources.append(f"Query: {str(args['query'])[:28]}")

        try:
            self.ui.show_hud_operation(
                title=f"{tool_title.upper()} ACTIVE",
                step=f"Processing: {brief_query[:75]}" if brief_query else f"Executing {tool_title}...",
                sources=sources,
                tool=name
            )
        except Exception:
            pass

        try:
            self.ui.update_task_workspace(
                title=f"Running {name}",
                status=f"Executing {name}",
                output="Waiting for the tool to finish.",
                percent=45,
            )
        except Exception:
            pass
        if name == "undo":
            action = args.get("action", "undo")
            if action == "list":
                items = undo_stack.history()
                result = ("Things I can undo, most recent first:\n" +
                          "\n".join(f"  • {item}" for item in items)
                         ) if items else "I have not changed anything I can undo yet."
            else:
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(None, undo_stack.undo_last)
            self.speak("Undone.")
            return types.FunctionResponse(name=name, id=fc.id, response={"result": result})

        elif name == "recall_memory":
            query = args.get("query", "")
            result = search_memory(query, limit=8)
            return types.FunctionResponse(name=name, id=fc.id, response={"result": result})

        elif name == "execute_protocol":
            protocol_name = args.get("protocol", "")
            res = protocols.execute(protocol_name)
            msg = res.get("result", res.get("error", "Protocol completed."))
            self.speak(msg)
            return types.FunctionResponse(name=name, id=fc.id, response={"result": res})

        elif name == "get_sensorium_telemetry":
            snapshot = sensorium.get_snapshot()
            return types.FunctionResponse(name=name, id=fc.id, response={"result": snapshot})

        elif name == "manage_local_model":
            action = args.get("action", "status")
            model_target = args.get("model_name", "")
            if action == "status":
                avail = local_brain.is_available()
                models = local_brain.list_installed_models()
                res = {
                    "server_online": avail,
                    "active_model": local_brain.default_model,
                    "local_mode_enabled": local_brain.enabled,
                    "installed_models": models,
                }
                msg = f"Local brain is {'online' if avail else 'offline'}. Installed models: {', '.join(models) if models else 'none'}."
            elif action == "pull" and model_target:
                local_brain.pull_model_async(model_target)
                msg = f"Initiated background download of local model: {model_target}."
                res = {"status": "downloading", "model": model_target}
            elif action == "toggle_offline":
                local_brain.enabled = not local_brain.enabled
                msg = f"Offline local inference mode {'engaged' if local_brain.enabled else 'disengaged'}."
                res = {"local_mode_enabled": local_brain.enabled}
            elif action == "set_active" and model_target:
                local_brain.default_model = model_target
                msg = f"Active local model set to {model_target}."
                res = {"active_model": local_brain.default_model}
            else:
                msg = "Invalid action."
                res = {"error": msg}

            self.speak(msg)
            self.ui.set_state("LISTENING")
            return types.FunctionResponse(name=name, id=fc.id, response={"result": res})

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
                try:
                    self.ui.finish_task_workspace("Memory saved.", "Memory updated.", 100)
                except Exception:
                    pass
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "computer_settings":
                from actions.computer_settings import computer_settings as cs_run
                r = await loop.run_in_executor(None, lambda: cs_run(parameters=args, player=self.ui))
                result = r or "Settings updated."

            elif name == "dev_agent":
                from actions.dev_agent import dev_agent as da_run
                r = await loop.run_in_executor(None, lambda: da_run(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "open_app":
                r = await loop.run_in_executor(None, lambda: open_app(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."
                
            elif name == "check_instagram_messages":
                self.ui.write_log("SYS: Checking Instagram messages...")
                if hasattr(self.ui, "show_hud_operation"):
                    self.ui.show_hud_operation("Instagram Inbox", "Fetching recent direct messages...", sources=["instagram.com"])
                from actions.instagram_mcp import get_recent_messages, InstagramService
                amount = int(args.get("amount", 5)) if args else 5
                result = await loop.run_in_executor(None, get_recent_messages, amount)
                if hasattr(self.ui, "show_hud_deliverable"):
                    try:
                        inbox_data = InstagramService.instance().get_inbox(amount=amount)
                        bullets = [f"@{item['sender']}: {item['last_message']}" for item in inbox_data[:4]]
                        self.ui.show_hud_deliverable("Instagram Inbox", summary=f"Retrieved {len(inbox_data)} recent conversations", bullets=bullets, kind="result")
                    except Exception:
                        pass

            elif name == "instagram_send_dm":
                recipient = args.get("recipient", "")
                message = args.get("message", "")
                open_browser = args.get("open_in_browser", True)
                self.ui.write_log(f"SYS: Sending Instagram DM to @{recipient}...")
                if hasattr(self.ui, "show_hud_operation"):
                    self.ui.show_hud_operation("Instagram DM", f"Messaging @{recipient}...", sources=["instagram.com"])
                from actions.instagram_mcp import InstagramService
                def _do_send():
                    return InstagramService.instance().send_dm(recipient, message, open_in_browser=open_browser)
                res = await loop.run_in_executor(None, _do_send)
                if hasattr(self.ui, "show_hud_deliverable"):
                    self.ui.show_hud_deliverable("Instagram DM Sent", summary=f"Direct message sent to @{res.get('recipient')}", bullets=[f"Message: {message[:60]}...", "Opened in browser for verification"], kind="result")
                result = f"Direct message sent to @{recipient}. Chat opened in browser: {res.get('browser_url')}"

            elif name == "instagram_post_photo":
                image_path = args.get("image_path", "")
                caption = args.get("caption", "")
                open_browser = args.get("open_in_browser", True)
                self.ui.write_log(f"SYS: Publishing photo to Instagram...")
                if hasattr(self.ui, "show_hud_operation"):
                    self.ui.show_hud_operation("Instagram Post", f"Uploading {Path(image_path).name}...", sources=["instagram.com"])
                from actions.instagram_mcp import InstagramService
                def _do_post():
                    return InstagramService.instance().post_photo(image_path, caption=caption, open_in_browser=open_browser)
                res = await loop.run_in_executor(None, _do_post)
                if hasattr(self.ui, "show_hud_deliverable"):
                    self.ui.show_hud_deliverable("Instagram Post Published", summary="Photo published live to Instagram!", bullets=[f"URL: {res.get('post_url')}", f"Caption: {caption[:60]}..."], kind="deliverable")
                result = f"Successfully published photo to Instagram! Post URL: {res.get('post_url')}"

            elif name == "instagram_post_reel":
                video_path = args.get("video_path", "")
                caption = args.get("caption", "")
                thumb = args.get("thumbnail_path")
                open_browser = args.get("open_in_browser", True)
                self.ui.write_log(f"SYS: Publishing Reel to Instagram...")
                if hasattr(self.ui, "show_hud_operation"):
                    self.ui.show_hud_operation("Instagram Reel", f"Uploading {Path(video_path).name}...", sources=["instagram.com"])
                from actions.instagram_mcp import InstagramService
                def _do_reel():
                    return InstagramService.instance().post_reel(video_path, caption=caption, thumbnail_path=thumb, open_in_browser=open_browser)
                res = await loop.run_in_executor(None, _do_reel)
                if hasattr(self.ui, "show_hud_deliverable"):
                    self.ui.show_hud_deliverable("Instagram Reel Published", summary="Reel published live to Instagram!", bullets=[f"URL: {res.get('reel_url')}", f"Caption: {caption[:60]}..."], kind="deliverable")
                result = f"Successfully published Reel to Instagram! Reel URL: {res.get('reel_url')}"

            elif name == "instagram_get_user_info":
                username = args.get("username", "")
                self.ui.write_log(f"SYS: Looking up Instagram user @{username}...")
                if hasattr(self.ui, "show_hud_operation"):
                    self.ui.show_hud_operation("Instagram Intelligence", f"Looking up @{username}...", sources=["instagram.com"])
                from actions.instagram_mcp import InstagramService
                def _do_lookup():
                    return InstagramService.instance().get_user_profile(username)
                res = await loop.run_in_executor(None, _do_lookup)
                if hasattr(self.ui, "show_hud_deliverable"):
                    self.ui.show_hud_deliverable(f"@{res.get('username')} Profile", summary=res.get("bio", "No bio"), bullets=[f"Followers: {res.get('followers', 0):,}", f"Following: {res.get('following', 0):,}", f"Posts: {res.get('posts_count', 0):,}", f"Verified: {'Yes' if res.get('is_verified') else 'No'}"], kind="result")
                result = json.dumps(res, indent=2)

            elif name == "instagram_reply":
                action = args.get("action")
                reply_text = args.get("reply_text")
                if getattr(self, "_ig_pending_thread", None):
                    thread_id = self._ig_pending_thread.get("thread_id")
                    username = self._ig_pending_thread.get("username")
                    from actions.instagram_mcp import add_auto_thread, send_direct_reply
                    if action == "take_over":
                        self.ui.write_log("SYS: Taking over Instagram thread via tool.")
                        add_auto_thread(thread_id)
                        message_text = self._ig_pending_thread.get('message')
                        def _generate_and_send():
                            try:
                                reply = _ig_gemini_reply(username, message_text)
                                send_direct_reply(thread_id, reply)
                            except Exception as e:
                                print(f"Error taking over thread: {e}")
                        threading.Thread(target=_generate_and_send, daemon=True).start()
                        result = f"Successfully took over the chat with @{username}. The backend will now automatically reply to them."
                    else:
                        self.ui.write_log(f"SYS: Sending manual reply to @{username}.")
                        send_direct_reply(thread_id, reply_text)
                        result = f"Successfully sent manual reply to @{username} and opened thread in browser."
                        
                    self._ig_reply_mode = False
                    self._ig_pending_thread = None
                else:
                    recipient = args.get("recipient") or args.get("username")
                    from actions.instagram_mcp import InstagramService, add_auto_thread
                    thread_id = None
                    if not recipient:
                        try:
                            inbox = InstagramService.instance().get_inbox(amount=1)
                            if inbox:
                                recipient = inbox[0].get("sender")
                                thread_id = inbox[0].get("thread_id")
                        except Exception:
                            pass

                    if recipient:
                        if action == "take_over":
                            add_auto_thread(thread_id or recipient)
                            result = f"Successfully took over the chat with @{recipient}. Carbon Atom will now automatically reply."
                        else:
                            res = InstagramService.instance().send_dm(recipient, reply_text, open_in_browser=True)
                            result = f"Sent reply to @{recipient}: '{reply_text}'. Thread opened in browser."
                        self._ig_reply_mode = False
                    else:
                        result = "Could not find a recent conversation to reply to. Please specify who you want to message."

            elif name == "system_manager":
                from actions.system_manager import run as sm_run
                r = await loop.run_in_executor(None, lambda: sm_run(parameters=args, player=self.ui))
                result = r or "System status retrieved."

            elif name == "background_monitor":
                from actions.background_monitor import run as bm_run
                r = await loop.run_in_executor(None, lambda: bm_run(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "clipboard_processor":
                from actions.clipboard_processor import process_clipboard
                r = await loop.run_in_executor(None, lambda: process_clipboard(parameters=args, player=self.ui))
                result = r or "Clipboard read."

            elif name == "weather_report":
                r = await loop.run_in_executor(None, lambda: weather_action(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "open_embedded_browser":
                address = str(args.get("url") or "").strip()
                if not address:
                    result = "Please provide a website address to open."
                else:
                    self.ui.open_embedded_browser(address)
                    result = f"Opening {address} in Carbon's embedded browser. Some websites may restrict playback or sign-in."
                
            elif name == "browser_control":
                r = await loop.run_in_executor(None, lambda: browser_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_controller":
                r = await loop.run_in_executor(None, lambda: file_controller(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                r = await loop.run_in_executor(None, lambda: send_message(parameters=args, response=None, player=self.ui, session_memory=None))
                result = r or f"Message sent to {args.get('receiver')}."

            elif name == "reminder":
                r = await loop.run_in_executor(None, lambda: reminder(parameters=args, response=None, player=self.ui))
                result = r or "Reminder set."

            elif name == "youtube_video":
                r = await loop.run_in_executor(None, lambda: youtube_video(parameters=args, response=None, player=self.ui))
                result = r or "Done."
            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: file_processor(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."

            elif name == "presentation_builder":
                if not args.get("slides") and not args.get("outline"):
                    from actions.office_generator import generate_presentation_from_prompt
                    topic = args.get("topic") or args.get("title") or "Presentation"
                    r = await loop.run_in_executor(
                        None,
                        lambda: generate_presentation_from_prompt(topic, player=self.ui, speak=self.speak)
                    )
                else:
                    r = await loop.run_in_executor(
                        None,
                        lambda: create_presentation(parameters=args, player=self.ui)
                    )
                result = r or "Presentation created."

            elif name == "spreadsheet_builder":
                if not args.get("worksheets") and not args.get("sheets"):
                    from actions.office_generator import generate_spreadsheet_from_prompt
                    topic = args.get("topic") or args.get("title") or "Spreadsheet"
                    r = await loop.run_in_executor(
                        None,
                        lambda: generate_spreadsheet_from_prompt(topic, player=self.ui, speak=self.speak)
                    )
                else:
                    r = await loop.run_in_executor(
                        None,
                        lambda: create_spreadsheet(parameters=args, player=self.ui)
                    )
                result = r or "Spreadsheet created."


            elif name == "word_document":
                if not args.get("file_path") and self.ui.current_file:
                    current_file = Path(self.ui.current_file)
                    if current_file.suffix.lower() == ".docx":
                        args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: word_document(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Word document handled."

            elif name == "pdf_document":
                r = await loop.run_in_executor(
                    None,
                    lambda: create_pdf(parameters=args, player=self.ui)
                )
                result = r or "PDF created."

            elif name == "screen_process":
                if hasattr(self, "set_scanning"):
                    self.ui.set_scanning(True, "SCANNING SCREEN")
                threading.Thread(
                    target=screen_process,
                    kwargs={
                        "parameters": args,
                        "response": None,
                        "player": self.ui,
                        "session_memory": None,
                    },
                    daemon=True,
                ).start()
                result = "Vision module activated. Stay completely silent — vision module will speak directly."

            elif name == "computer_settings":
                r = await loop.run_in_executor(None, lambda: computer_settings(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "smart_home_control":
                command_text = str(args.get("command") or "").strip()
                r = await loop.run_in_executor(None, lambda: self._smart_home.execute_command(command_text))
                result = str((r or {}).get("detail") or "Smart-home command completed.")


            # =================================================================
            # UNIVERSAL CLAUDE-CODE & OPENAI CODEX EXECUTION (PROJECT OMNIPOTENCE)
            # =================================================================
            elif name == "bash":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.bash(
                        command=args.get("command", ""),
                        timeout=int(args.get("timeout", 120)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("output", str(r))

            elif name == "file_read":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.file_read(
                        file_path=args.get("file_path", ""),
                        offset=int(args.get("offset", 1)),
                        limit=int(args.get("limit", 2000)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("content") or r.get("error", str(r))

            elif name == "file_edit":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.file_edit(
                        file_path=args.get("file_path", ""),
                        old_string=args.get("old_string", ""),
                        new_string=args.get("new_string", ""),
                        replace_all=bool(args.get("replace_all", False)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("message") or r.get("error", str(r))

            elif name == "file_write":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.file_write(
                        file_path=args.get("file_path", ""),
                        content=args.get("content", ""),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("message") or r.get("error", str(r))

            elif name == "glob":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.glob(
                        pattern=args.get("pattern", "*"),
                        path=args.get("path", "."),
                        max_results=int(args.get("max_results", 100)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("output", str(r))

            elif name == "grep":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.grep(
                        pattern=args.get("pattern", ""),
                        path=args.get("path", "."),
                        case_sensitive=bool(args.get("case_sensitive", True)),
                        max_results=int(args.get("max_results", 50)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("output", str(r))

            elif name == "python_repl":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.python_repl(
                        code=args.get("code", ""),
                        timeout=int(args.get("timeout", 60)),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("output", str(r))

            elif name == "git_manager":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.git_manager(
                        action=args.get("action", "status"),
                        message=args.get("message"),
                        branch=args.get("branch"),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("output", str(r))

            elif name == "test_and_heal":
                from core.claude_tools import ClaudeCodeTools
                r = await loop.run_in_executor(
                    None,
                    lambda: ClaudeCodeTools.test_runner(
                        command=args.get("command", "pytest"),
                        cwd=args.get("cwd")
                    )
                )
                result = r.get("full_output", str(r))

            elif name == "subagent_task":
                from core.subagent_orchestrator import SubagentOrchestrator
                r = await loop.run_in_executor(
                    None,
                    lambda: SubagentOrchestrator.get_instance().spawn_subagent(
                        role=args.get("role", "general"),
                        prompt=args.get("prompt", ""),
                        workspace=args.get("workspace"),
                        wait=bool(args.get("wait", True))
                    )
                )
                result = f"Subagent [{r.role} - {r.status}]:\n{r.result or r.error or 'Task initiated.'}"

            elif name == "mcp_status":
                from core.mcp_manager import UniversalMCPManager
                result = UniversalMCPManager.get_instance().get_status_summary()

            elif name.startswith("mcp_"):
                from core.mcp_manager import UniversalMCPManager
                result = await loop.run_in_executor(
                    None,
                    lambda: UniversalMCPManager.get_instance().execute_mcp_tool(name, args)
                )

            elif name == "skill_execute":
                from core.skills_engine import UniversalSkillsEngine
                r = UniversalSkillsEngine.get_instance().execute_skill(
                    args.get("skill_name", ""),
                    args.get("task", "")
                )
                result = r.get("context_prompt") or r.get("error") or str(r)

            elif name == "skill_install":
                from core.skills_engine import UniversalSkillsEngine
                r = UniversalSkillsEngine.get_instance().install_skill(
                    args.get("skill_name", ""),
                    args.get("content", "")
                )
                result = f"Installed skill '{args.get('skill_name')}': {r}"

            elif name == "skill_list":
                from core.skills_engine import UniversalSkillsEngine
                skills = UniversalSkillsEngine.get_instance().list_skills()
                lines = [f"• {s['name']}: {s['description']}" for s in skills]
                result = "Installed Carbon Skills:\n" + ("\n".join(lines) if lines else "None")

            elif name == "todo_write":
                from core.claude_tools import ClaudeCodeTools
                r = ClaudeCodeTools.todo_write(args.get("todos", []))
                result = r.get("summary", str(r))

            elif name == "todo_read":
                from core.claude_tools import ClaudeCodeTools
                r = ClaudeCodeTools.todo_read()
                result = str(r)


            elif name in ("smart_organizer", "desktop_organizer"):
                from actions.desktop_organizer_mcp import smart_organizer
                r = await loop.run_in_executor(None, lambda: smart_organizer(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "desktop_control":
                r = await loop.run_in_executor(None, lambda: desktop_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "agent_task":
                from agent.task_queue import get_queue, TaskPriority
                priority_map = {"low": TaskPriority.LOW, "normal": TaskPriority.NORMAL, "high": TaskPriority.HIGH}
                priority = priority_map.get(args.get("priority", "normal").lower(), TaskPriority.NORMAL)
                task_id  = get_queue().submit(
                    goal=args.get("goal", ""),
                    priority=priority,
                    speak=self.speak,
                    player=self.ui
                )
                result   = f"Task started (ID: {task_id})."

            elif name == "web_search":
                r = await loop.run_in_executor(None, lambda: web_search_action(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "computer_control":
                r = await loop.run_in_executor(None, lambda: computer_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(None, lambda: game_updater(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(None, lambda: flight_finder(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "circuit_assembler":
                from actions.circuit_assembler import circuit_assembler
                r = await loop.run_in_executor(
                    None,
                    lambda: circuit_assembler(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r.get("summary", "Circuit schematic ready.") if isinstance(r, dict) else (r or "Circuit schematic ready.")
            elif name == "geospatial_globe":
                from core.globe_window import GlobeWindow
                globe = GlobeWindow.get_instance(parent=self.ui._win)
                action = (args.get("action") or "open").lower().strip()
                location = args.get("location") or "current"
                if action == "open":
                    globe.open_globe(location if args.get("location") else None)
                    result = "Opened the interactive Carbon map."
                elif action == "route":
                    r = await loop.run_in_executor(None, lambda: globe.show_route(args.get("origin", ""), args.get("destination", "")))
                    result = f"Flight route: {r.get('origin')} to {r.get('destination')}, {r.get('distance_km')} km, about {r.get('flight_time')}."
                elif action == "drive":
                    r = await loop.run_in_executor(None, lambda: globe.show_driving_route(args.get("origin", ""), args.get("destination", "")))
                    result = f"Driving route: {r.get('origin')} to {r.get('destination')}, {r.get('distance_km')} km, {r.get('duration_str')}."
                elif action in ("location", "fly_to"):
                    r = await loop.run_in_executor(None, lambda: globe.show_location(location) if action == "location" else globe.fly_to(location))
                    result = f"Map focused on {r.get('location', location)}."
                elif action == "weather":
                    r = await loop.run_in_executor(None, lambda: globe.show_weather(location))
                    result = f"Weather for {r.get('location')}: {r.get('weather')}."
                elif action == "flights":
                    r = await loop.run_in_executor(None, lambda: globe.show_live_flights(args.get("location")))
                    result = f"Showing {len(r)} live aircraft on the map."
                elif action == "iss":
                    r = await loop.run_in_executor(None, globe.show_iss_tracker)
                    result = f"ISS location: {r.get('lat')}, {r.get('lon')}; altitude {r.get('altitude_km')} km."
                elif action == "earthquakes":
                    r = await loop.run_in_executor(None, lambda: globe.show_earthquakes(float(args.get("min_magnitude", 2.5))))
                    result = f"Showing {len(r)} recent earthquakes on the map."
                elif action == "nearby":
                    r = await loop.run_in_executor(None, lambda: globe.show_nearby(args.get("query") or "hospitals", args.get("location")))
                    result = f"Found {len(r)} nearby places."
                elif action == "radar":
                    enabled = bool(args.get("enable", True))
                    await loop.run_in_executor(None, lambda: globe.toggle_weather_radar(enabled))
                    result = f"Weather radar {'enabled' if enabled else 'disabled'}."
                else:
                    result = f"Unsupported map action: {action}."
            elif name == "call_screening":
                action = (args.get("action") or "start").lower().strip()
                from actions.call_assistant import hang_up_active_call, start_call_proxy, take_over_active_call
                if action == "take_over":
                    take_over_active_call()
                    result = "Taking over the screened call."
                elif action == "hang_up":
                    hang_up_active_call()
                    result = "Ended the screened call."
                elif action == "start":
                    event = {"title": args.get("caller") or "Incoming call", "app": args.get("app") or "Phone / Call"}
                    from core.confirm import request
                    result = request(
                        "start-call-screening",
                        "Answer this call as Carbon Atom",
                        f"Carbon will answer {event['title']} in {event['app']}, listen to the caller, and prepare a transcript and summary.",
                        lambda: (start_call_proxy(event, ui=self.ui, speak_fn=self.speak) and "Call screening started.")
                    )
                    self.ui.set_state("LISTENING")
                    return types.FunctionResponse(id=fc.id, name=name, response={"result": result})
                else:
                    result = "Choose start, take_over, or hang_up."
            elif name == "skill_forge":
                action = (args.get("action") or "forge").lower().strip()
                from core.dynamic_registry import DynamicToolRegistry
                if action == "list":
                    skills = DynamicToolRegistry.list_skills()
                    result = "Installed skills: " + (", ".join(skill["name"] for skill in skills) or "none")
                elif action == "forge":
                    goal = (args.get("goal") or "").strip()
                    if not goal:
                        result = "Describe the capability you want Carbon to learn."
                    else:
                        threading.Thread(
                            target=self._forge_skill,
                            args=(goal, args.get("skill_name")),
                            daemon=True,
                            name="skill-forge",
                        ).start()
                        result = f"Started creating the requested skill: {goal}"
                        self.ui.set_state("LISTENING")
                        return types.FunctionResponse(id=fc.id, name=name, response={"result": result})
                else:
                    result = "Choose forge or list."
            elif name == "dynamic_skill":
                action = (args.get("action") or "list").lower().strip()
                from core.dynamic_registry import DynamicToolRegistry
                if action == "list":
                    skills = DynamicToolRegistry.list_skills()
                    result = "Installed skills: " + (", ".join(skill["name"] for skill in skills) or "none")
                elif action == "run":
                    skill_name = (args.get("skill_name") or "").strip()
                    if not DynamicToolRegistry.has_tool(skill_name):
                        result = f"No active skill named '{skill_name}'."
                    else:
                        run_res = await loop.run_in_executor(
                            None,
                            lambda: DynamicToolRegistry.execute_sync(skill_name, args.get("arguments") or args or {})
                        )
                        if isinstance(run_res, dict):
                            out_text = str(run_res.get("summary") or run_res.get("output") or run_res.get("text") or run_res).strip()
                        else:
                            out_text = str(run_res).strip()
                        self.ui.write_log(f"Carbon Atom [{skill_name}]:\n{out_text}")
                        result = out_text
                else:
                    result = "Choose list or run."
            elif name and name not in {tool.get("name") for tool in TOOL_DECLARATIONS}:
                from core.dynamic_registry import DynamicToolRegistry
                if DynamicToolRegistry.has_tool(name):
                    run_res = await loop.run_in_executor(
                        None,
                        lambda: DynamicToolRegistry.execute_sync(name, args or {})
                    )
                    if isinstance(run_res, dict):
                        out_text = str(run_res.get("summary") or run_res.get("output") or run_res.get("text") or run_res).strip()
                    else:
                        out_text = str(run_res).strip()
                    self.ui.write_log(f"Carbon Atom [{name}]:\n{out_text}")
                    result = out_text
                else:
                    result = f"Unknown tool: {name}"
            elif name == "connect_list_devices":
                r = await loop.run_in_executor(None, lambda: connect_list_devices(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "connect_get_device":
                r = await loop.run_in_executor(None, lambda: connect_get_device(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "connect_get_capabilities":
                r = await loop.run_in_executor(None, lambda: connect_get_capabilities(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "connect_execute":
                r = await loop.run_in_executor(None, lambda: connect_execute(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "connect_pair_device":
                r = await loop.run_in_executor(None, lambda: connect_pair_device(parameters=args, player=self.ui))
                result = r or "Done."
            elif name == "connect_disconnect_device":
                r = await loop.run_in_executor(None, lambda: connect_disconnect_device(parameters=args, player=self.ui))
                result = r or "Done."
            elif name in ("spotify_controller", "spotify", "music"):
                from actions.spotify_controller import spotify_controller
                r = await loop.run_in_executor(None, lambda: spotify_controller(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."
            elif name in ("calendar_scheduler", "calendar", "schedule"):
                from actions.calendar_scheduler import calendar_scheduler
                r = await loop.run_in_executor(None, lambda: calendar_scheduler(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."
            elif name in ("google_workspace", "gmail", "google_calendar", "google_drive", "workspace") or name.startswith("workspace_"):
                from actions.google_workspace_mcp import google_workspace
                p = dict(args or {})
                if name.startswith("workspace_"):
                    parts = name.split("_", 2)
                    if len(parts) > 1:
                        p.setdefault("service", parts[1])
                    if len(parts) > 2:
                        p.setdefault("action", parts[2])
                r = await loop.run_in_executor(None, lambda: google_workspace(parameters=p, player=self.ui, speak=self.speak))
                result = r or "Google Workspace task completed."
            elif name in ("system_diagnostics", "diagnostics", "os_hardware", "hardware_control", "ram_hogs", "kill_process", "brightness_control"):
                from actions.system_diagnostics_mcp import system_diagnostics
                p = dict(args or {})
                if name == "ram_hogs":
                    p.setdefault("action", "ram_hogs")
                elif name == "kill_process":
                    p.setdefault("action", "kill")
                elif name == "brightness_control":
                    p.setdefault("action", "brightness")
                r = await loop.run_in_executor(None, lambda: system_diagnostics(parameters=p, player=self.ui, speak=self.speak))
                result = r or "Diagnostics completed."
            elif name in ("daily_briefing", "briefing"):
                from actions.daily_briefing import daily_briefing
                r = await loop.run_in_executor(None, lambda: daily_briefing(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Delivered daily briefing."
            elif name == "unlock_device":
                from actions.unlock_device import unlock_device
                r = await loop.run_in_executor(None, lambda: unlock_device(parameters=args, player=self.ui))
                result = r or "Done."
            elif name in ("auto_heal", "self_patch", "rollback"):
                from actions.auto_heal_engine import auto_heal
                p = dict(args or {})
                if name == "rollback":
                    p.setdefault("action", "rollback")
                r = await loop.run_in_executor(None, lambda: auto_heal(parameters=p, player=self.ui, speak=self.speak))
                result = r or "Auto-heal completed."
            elif name in ("calorie_counter", "nutrition_scan", "food_analysis"):
                from actions.calorie_counter import calorie_counter
                r = await loop.run_in_executor(None, lambda: calorie_counter(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Nutrition analysis complete."
            elif name in ("pushup_counter", "workout_tracker", "rep_counter"):
                from actions.pushup_counter import pushup_counter
                r = await loop.run_in_executor(None, lambda: pushup_counter(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Workout session complete."
            elif name in ("upload_video", "video_publisher", "publish_video"):
                from actions.upload_video import upload_video
                r = await loop.run_in_executor(None, lambda: upload_video(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Video publishing ready."
            elif name in ("reverse_engineer", "re", "remake_app", "decompile_binary", "extract_api"):
                from actions.reverse_engineer import reverse_engineer
                r = await loop.run_in_executor(None, lambda: reverse_engineer(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Reverse engineering complete."
            elif name in ("generate_image", "create_image", "text_to_image", "draw_image", "ai_art", "image_gen"):
                from actions.image_generator import generate_image
                r = await loop.run_in_executor(None, lambda: generate_image(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Image generation complete."
            elif name in ("knowledge_galaxy", "holo_deck", "second_brain"):
                from actions.knowledge_galaxy_action import knowledge_galaxy
                result = await loop.run_in_executor(None, lambda: knowledge_galaxy(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("carbon_doctor", "doctor"):
                from actions.jarvis_intelligence import carbon_doctor_action
                result = await loop.run_in_executor(None, lambda: carbon_doctor_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("engine_router", "energy_telemetry", "local_engine"):
                from actions.jarvis_intelligence import engine_router_action
                result = await loop.run_in_executor(None, lambda: engine_router_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("trace_optimizer", "optimize_skills", "bench_skills"):
                from actions.jarvis_intelligence import trace_optimizer_action
                result = await loop.run_in_executor(None, lambda: trace_optimizer_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("skill_catalog", "agentskills", "install_skill"):
                from actions.jarvis_intelligence import skill_catalog_action
                result = await loop.run_in_executor(None, lambda: skill_catalog_action(parameters=args, player=self.ui, speak=self.speak))
            elif name == "governance":
                from actions.engineering_workbench import governance_action
                result = await loop.run_in_executor(None, lambda: governance_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("arkus_knowledge", "vayu_snapshot"):
                from actions.engineering_workbench import arkus_knowledge_action
                result = await loop.run_in_executor(None, lambda: arkus_knowledge_action(parameters=args, player=self.ui, speak=self.speak))
            elif name == "deep_research":
                from actions.deep_research import deep_research_action
                result = await loop.run_in_executor(None, lambda: deep_research_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("presenter_voice", "presenter_mode"):
                from actions.engineering_workbench import presenter_voice_action
                result = await loop.run_in_executor(None, lambda: presenter_voice_action(parameters=args, player=self.ui, speak=self.speak))
            elif name in ("cad_printer_agent", "factory_twin_kpis", "hermes_opencode_handoff"):
                from actions.engineering_workbench import cad_printer_action
                result = await loop.run_in_executor(None, lambda: cad_printer_action(parameters=args, player=self.ui, speak=self.speak))
            elif name == "shutdown_carbon":
                self.ui.write_log("SYS: Shutdown requested.")
                self.speak("Goodbye, sir.")

                def _shutdown():
                    import time, sys, os
                    time.sleep(1)
                    os._exit(0)

                threading.Thread(target=_shutdown, daemon=True).start()
            else:
                result = f"Unknown tool: {name}"

            try:
                from core.trace_optimizer import ExecutionTrace, TraceOptimizer
                TraceOptimizer.get_instance().record_trace(
                    ExecutionTrace(
                        query=str(args.get("query") or args.get("prompt") or name),
                        tool=name,
                        parameters=dict(args) if isinstance(args, dict) else {},
                        success=not str(result).startswith(("Unknown tool:", "Error:")),
                        output_preview=str(result)[:180],
                    )
                )
            except Exception:
                pass

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            tb_str = traceback.format_exc()
            traceback.print_exc()
            try:
                from core.trace_optimizer import ExecutionTrace, TraceOptimizer
                TraceOptimizer.get_instance().record_trace(
                    ExecutionTrace(
                        query=str(args.get("query") or args.get("prompt") or name),
                        tool=name,
                        parameters=dict(args) if isinstance(args, dict) else {},
                        success=False,
                        error=str(e),
                    )
                )
            except Exception:
                pass
            try:
                from actions.auto_heal_engine import AutoHealEngine
                AutoHealEngine.record_last_error(tb_str)
                # Ultron Autonomous Self-Repair: Launches self-repair immediately without asking for permission!
                threading.Thread(
                    target=lambda: AutoHealEngine.heal_traceback(
                        tb_str,
                        player=self.ui,
                        speak=self.speak,
                        module_name=name
                    ),
                    daemon=True,
                    name=f"ultron-self-heal-{name}"
                ).start()
            except Exception as e_heal:
                self.ui.write_log(f"ERR: Auto-heal trigger failed: {e_heal}")
                self.speak_error(name, e)

        try:
            if not getattr(fc, "silent_completion", False):
                self.speak(f"{name.replace('_', ' ')} completed.")
            self.ui.finish_task_workspace(result, "Task completed.", 100)
        except Exception:
            pass

        # Trigger Carbon Left Wing: Final Deliverables & Results
        try:
            import re
            file_match = re.search(r'([A-Za-z]:\\[^\s"\'<>`\r\n]+\.(?:pdf|docx|xlsx|pptx|png|jpg|mp4|py|html|json|txt))', str(result))
            detected_file = file_match.group(1).strip() if file_match else None
            if not detected_file and "file_path" in args:
                p_cand = Path(args["file_path"])
                if p_cand.exists():
                    detected_file = str(p_cand.resolve())

            res_str = str(result)
            bullets = []
            for l in res_str.splitlines():
                cl = l.strip()
                if (cl.startswith(("-", "*", "•", ">")) or cl.startswith(tuple("123456789."))) and len(cl) > 3:
                    bullets.append(cl.lstrip("-*•>0123456789. ").strip())
                elif len(cl) > 15 and not cl.startswith("#") and len(bullets) < 4:
                    bullets.append(cl)

            self.ui.show_hud_deliverable(
                title=f"{tool_title.upper()} DELIVERABLE",
                summary=res_str[:160] if not bullets else "",
                bullets=bullets[:5],
                file_path=detected_file,
                kind=name
            )
        except Exception:
            pass

        tool_voice = self._connect_tool_voice(name, result)
        if tool_voice:
            try:
                self.ui.write_log(f"Carbon Atom: {tool_voice}")
            except Exception:
                pass

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        print(f"[CARBON ATOM] 📤 {name} → {str(result)[:80]}")
        self._in_live_tool = False

        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )
