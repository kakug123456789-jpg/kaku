/**
 * KAKU — Mission Control Dashboard Frontend Logic
 * WebSocket Event Listener, Audio Visualizer, and Real-time Telemetry.
 */

document.addEventListener("DOMContentLoaded", () => {
    const wsHost = window.location.host;
    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const eventWsUrl = `${wsProto}//${wsHost}/ws/events`;

    // DOM Elements
    const chatFeed = document.getElementById("chat-feed");
    const chatForm = document.getElementById("chat-form");
    const userInput = document.getElementById("user-input");
    const vadStatus = document.getElementById("vad-status");
    const valTablet = document.getElementById("val-tablet");
    const pillTablet = document.getElementById("pill-tablet");
    const streamRms = document.getElementById("stream-rms");
    const metricCpu = document.getElementById("metric-cpu");
    const metricRam = document.getElementById("metric-ram");
    const metricBattery = document.getElementById("metric-battery");
    const fillCpu = document.getElementById("fill-cpu");
    const fillRam = document.getElementById("fill-ram");
    const canvas = document.getElementById("waveform-canvas");
    const ctx = canvas.getContext("2d");
    const connectionBanner = document.getElementById("connection-banner");
    const msgCounter = document.getElementById("msg-counter");
    const btnVoiceReply = document.getElementById("btn-voice-reply");
    const btnMic = document.getElementById("btn-mic");

    let currentRms = 0;
    let isSpeaking = false;
    let eventWs = null;
    let messageCount = 0;
    let lastSpeechStartTimestamp = null;
    let connectedBannerTimeout = null;
    let speakReplies = true;
    let currentModeId = 1;

    // =========================================================================
    // Web Audio API — Notification Beep
    // =========================================================================
    let audioCtx = null;

    /**
     * Plays a subtle 440Hz beep for 100ms using the Web Audio API OscillatorNode.
     * No external audio files needed.
     */
    function playNotificationBeep() {
        try {
            if (!audioCtx) {
                audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            }
            const oscillator = audioCtx.createOscillator();
            const gainNode = audioCtx.createGain();

            oscillator.type = "sine";
            oscillator.frequency.setValueAtTime(440, audioCtx.currentTime);
            gainNode.gain.setValueAtTime(0.15, audioCtx.currentTime);
            gainNode.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.1);

            oscillator.connect(gainNode);
            gainNode.connect(audioCtx.destination);

            oscillator.start(audioCtx.currentTime);
            oscillator.stop(audioCtx.currentTime + 0.1);
        } catch (err) {
            // Audio context may not be available in all environments
        }
    }

    // =========================================================================
    // Connection Status Banner
    // =========================================================================

    function showConnectionBanner(connected) {
        if (connectedBannerTimeout) {
            clearTimeout(connectedBannerTimeout);
            connectedBannerTimeout = null;
        }
        connectionBanner.style.display = "block";
        if (connected) {
            connectionBanner.className = "connection-banner connected";
            connectionBanner.textContent = "✅ Connected";
            // Auto-hide the green banner after 2 seconds
            connectedBannerTimeout = setTimeout(() => {
                connectionBanner.style.display = "none";
            }, 2000);
        } else {
            connectionBanner.className = "connection-banner disconnected";
            connectionBanner.textContent = "⚠️ Disconnected — Reconnecting...";
        }
    }

    // =========================================================================
    // Message Count Tracking
    // =========================================================================

    function incrementMessageCount() {
        messageCount++;
        if (msgCounter) {
            msgCounter.textContent = `${messageCount} msg${messageCount !== 1 ? "s" : ""}`;
        }
    }

    // =========================================================================
    // Typing Indicator
    // =========================================================================

    function showTypingIndicator() {
        removeTypingIndicator();
        const indicator = document.createElement("div");
        indicator.className = "typing-indicator";
        indicator.id = "typing-indicator";
        indicator.innerHTML = `
            <span class="typing-label">KAKU is thinking</span>
            <div class="typing-dots">
                <span></span><span></span><span></span>
            </div>
        `;
        chatFeed.appendChild(indicator);
        chatFeed.scrollTop = chatFeed.scrollHeight;
    }

    function removeTypingIndicator() {
        const existing = document.getElementById("typing-indicator");
        if (existing) existing.remove();
    }

    // 1. Establish WebSocket Connection
    function connectEventSocket() {
        eventWs = new WebSocket(eventWsUrl);

        eventWs.onopen = () => {
            console.log("[KakuDashboard] Connected to event stream.");
            showConnectionBanner(true);
        };

        eventWs.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);
                handleStreamEvent(data);
            } catch (err) {
                console.error("Failed to parse event:", err);
            }
        };

        eventWs.onclose = () => {
            console.warn("[KakuDashboard] Disconnected. Reconnecting in 3s...");
            showConnectionBanner(false);
            setTimeout(connectEventSocket, 3000);
        };
    }

    function handleStreamEvent(data) {
        if (data.event === "speech_start") {
            isSpeaking = true;
            currentRms = data.rms || 800;
            vadStatus.textContent = "🎙️ Speech Active";
            vadStatus.style.borderColor = "var(--accent-cyan)";
            vadStatus.style.color = "var(--accent-cyan)";
            streamRms.textContent = currentRms.toFixed(1);
            // Track speech_start timestamp for latency calculation
            if (data.timestamp) {
                lastSpeechStartTimestamp = new Date(data.timestamp).getTime();
            }
        } else if (data.event === "speech_end") {
            isSpeaking = false;
            currentRms = 0;
            vadStatus.textContent = "⚡ Reasoning...";
            vadStatus.style.color = "var(--status-yellow)";
            streamRms.textContent = "0.0";
        } else if (data.event === "transcription") {
            // Calculate approximate latency from speech_start to transcription
            let latencyStr = "";
            if (lastSpeechStartTimestamp && data.timestamp) {
                const transcriptionTime = new Date(data.timestamp).getTime();
                const latencyMs = transcriptionTime - lastSpeechStartTimestamp;
                if (latencyMs > 0 && latencyMs < 30000) {
                    latencyStr = ` (${latencyMs}ms)`;
                }
            }
            appendMessage("User", data.text, "user-msg", latencyStr);
            vadStatus.textContent = "VAD Idle";
            vadStatus.style.color = "var(--accent-cyan)";
            lastSpeechStartTimestamp = null;
        } else if (data.event === "response") {
            // Skip events originating from the HTTP /api/chat call (already rendered by fetch handler)
            if (data.source === "api") return;
            appendMessage("KAKU", data.text, "assistant-msg", "", data.options || []);
            vadStatus.textContent = "VAD Idle";
            playNotificationBeep();
        } else if (data.event === "mode_changed" && data.mode) {
            applyModeUI(data.mode);
        } else if (data.event === "ping") {
            if (eventWs && eventWs.readyState === WebSocket.OPEN) {
                eventWs.send(JSON.stringify({ event: "pong" }));
            }
        }
    }

    // 2. Chat UI Helpers
    function appendMessage(sender, text, className, latencyStr, options = []) {
        removeTypingIndicator();

        const msgDiv = document.createElement("div");
        msgDiv.className = `message ${className} new-msg`;
        
        const now = new Date();
        const timeStr = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

        const latencyTag = latencyStr ? `<span class="latency-tag">${escapeHtml(latencyStr)}</span>` : "";

        msgDiv.innerHTML = `
            <div class="msg-header">
                <span class="sender-tag">${sender}</span>
                <span class="time-tag">${timeStr}${latencyTag}</span>
            </div>
            <div class="msg-content">${escapeHtml(text)}</div>
        `;

        if (Array.isArray(options) && options.length > 0) {
            const optWrap = document.createElement("div");
            optWrap.className = "clarify-options";
            options.forEach((optLabel) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "clarify-chip";
                btn.textContent = optLabel;
                btn.addEventListener("click", () => {
                    // Send selection (strip leading "1. " if present or send raw label)
                    const numMatch = optLabel.match(/^(\d+)\./);
                    userInput.value = numMatch ? numMatch[1] : optLabel;
                    chatForm.dispatchEvent(new Event("submit"));
                });
                optWrap.appendChild(btn);
            });
            msgDiv.appendChild(optWrap);
        }

        chatFeed.appendChild(msgDiv);
        chatFeed.scrollTop = chatFeed.scrollHeight;

        incrementMessageCount();

        // Remove "new-msg" badge class after animation completes
        setTimeout(() => {
            msgDiv.classList.remove("new-msg");
        }, 2200);
    }

    function escapeHtml(text) {
        const div = document.createElement("div");
        div.textContent = text;
        return div.innerHTML;
    }

    // 3. User Input Submission (HTTP API)
    chatForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const query = userInput.value.trim();
        if (!query) return;

        appendMessage("User", query, "user-msg");
        userInput.value = "";

        // Show typing indicator while waiting for response
        showTypingIndicator();

        try {
            const res = await fetch("/api/chat", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message: query, speak: speakReplies })
            });
            const data = await res.json();
            removeTypingIndicator();
            if (data.reply) {
                const latStr = data.latency_ms ? ` (${Math.round(data.latency_ms)}ms)` : "";
                appendMessage("KAKU", data.reply, "assistant-msg", latStr, data.options || []);
                playNotificationBeep();
            } else if (data.error) {
                appendMessage("KAKU", data.error, "assistant-msg");
            }
        } catch (err) {
            removeTypingIndicator();
            appendMessage("KAKU", `Encountered communication error: ${err.message}`, "assistant-msg");
        }
    });

    // 3b. Keyboard Shortcuts, Voice Reply Toggle & Browser Mic Push-to-Talk
    userInput.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
            userInput.value = "";
            e.preventDefault();
        }
    });

    if (btnVoiceReply) {
        btnVoiceReply.addEventListener("click", () => {
            speakReplies = !speakReplies;
            btnVoiceReply.classList.toggle("active", speakReplies);
            btnVoiceReply.textContent = speakReplies ? "🔊 Voice On" : "🔇 Voice Muted";
        });
    }

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (btnMic) {
        if (!SpeechRecognition) {
            btnMic.title = "Browser SpeechRecognition unavailable (use Laptop Voice Daemon)";
            btnMic.style.opacity = "0.5";
        } else {
            const recognition = new SpeechRecognition();
            recognition.lang = "en-US";
            recognition.interimResults = false;
            recognition.maxAlternatives = 1;

            let recognizing = false;
            btnMic.addEventListener("click", () => {
                if (recognizing) {
                    recognition.stop();
                    return;
                }
                recognizing = true;
                btnMic.classList.add("listening");
                vadStatus.textContent = "🎙️ Browser Mic Active";
                recognition.start();
            });

            recognition.onresult = (event) => {
                const transcript = event.results[0][0].transcript;
                if (transcript) {
                    userInput.value = transcript;
                    chatForm.dispatchEvent(new Event("submit"));
                }
            };

            recognition.onend = () => {
                recognizing = false;
                btnMic.classList.remove("listening");
                vadStatus.textContent = "VAD Idle";
            };

            recognition.onerror = () => {
                recognizing = false;
                btnMic.classList.remove("listening");
                vadStatus.textContent = "VAD Idle";
            };
        }
    }

    // 4. Quick Action Buttons
    const actionBtns = {
        "btn-action-time": "what time is it",
        "btn-action-status": "system status",
        "btn-action-apps": "what is running",
        "btn-action-shot": "take a screenshot",
        "btn-action-vol": "set volume to 50%",
        "btn-action-lock": "lock my pc"
    };

    Object.entries(actionBtns).forEach(([btnId, prompt]) => {
        const el = document.getElementById(btnId);
        if (el) {
            el.addEventListener("click", () => {
                userInput.value = prompt;
                chatForm.dispatchEvent(new Event("submit"));
            });
        }
    });

    document.getElementById("btn-clear-chat")?.addEventListener("click", () => {
        chatFeed.innerHTML = "";
        messageCount = 0;
        if (msgCounter) {
            msgCounter.textContent = "0 msgs";
        }
    });

    // 5. Periodic Telemetry & Status Fetch
    const pillOllama = document.getElementById("pill-ollama");
    const valOllama = document.getElementById("val-ollama");

    async function fetchTelemetry() {
        try {
            const [telRes, statusRes] = await Promise.all([
                fetch("/api/telemetry"),
                fetch("/api/status"),
            ]);
            if (telRes.ok) {
                const data = await telRes.json();
                if (data.cpu_percent !== undefined) {
                    metricCpu.textContent = `${data.cpu_percent}%`;
                    fillCpu.style.width = `${data.cpu_percent}%`;
                }
                if (data.ram_percent !== undefined) {
                    metricRam.textContent = `${data.ram_percent}%`;
                    fillRam.style.width = `${data.ram_percent}%`;
                }
                if (data.battery) {
                    metricBattery.textContent = data.battery;
                }
                if (data.audio_nodes_connected > 0) {
                    valTablet.textContent = `PC Mic Active`;
                    pillTablet.querySelector(".status-dot").className = "status-dot green";
                } else {
                    valTablet.textContent = currentModeId === 1 ? "Locked (M1)" : "Connecting...";
                    pillTablet.querySelector(".status-dot").className = currentModeId === 1 ? "status-dot red" : "status-dot yellow";
                }
                const metricSpecs = document.getElementById("metric-specs");
                if (metricSpecs && data.ram_total_gb) {
                    metricSpecs.textContent = `${data.cpu_cores}C • ${data.ram_total_gb}GB`;
                }
            }
            if (statusRes.ok && pillOllama && valOllama) {
                const status = await statusRes.json();
                if (status.llm_reachable) {
                    valOllama.textContent = status.llm_model || "Online";
                    pillOllama.querySelector(".status-dot").className = "status-dot green";
                } else {
                    valOllama.textContent = "Offline";
                    pillOllama.querySelector(".status-dot").className = "status-dot red";
                }
            }
        } catch (e) {
            // Ignore telemetry fetch errors
        }
    }
    setInterval(fetchTelemetry, 3000);
    fetchTelemetry();

    // 6. Audio Waveform Oscilloscope Animation
    let phase = 0;
    function renderWaveform() {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        
        ctx.lineWidth = isSpeaking ? 3 : 1.5;
        ctx.strokeStyle = isSpeaking ? "#00d2ff" : "rgba(0, 210, 255, 0.35)";
        ctx.shadowBlur = isSpeaking ? 12 : 4;
        ctx.shadowColor = "#00d2ff";

        ctx.beginPath();
        const midY = canvas.height / 2;
        const amplitude = isSpeaking ? Math.min(45, (currentRms / 15) + 15) : 8;
        const frequency = isSpeaking ? 0.05 : 0.02;

        for (let x = 0; x < canvas.width; x++) {
            const y = midY + Math.sin(x * frequency + phase) * amplitude * Math.sin(x / canvas.width * Math.PI);
            if (x === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        }
        ctx.stroke();

        phase += isSpeaking ? 0.15 : 0.04;
        requestAnimationFrame(renderWaveform);
    }
    renderWaveform();
    connectEventSocket();

    // 7. Personal Voice Cloning Controls
    const voiceModeBadge = document.getElementById("voice-mode-badge");
    const voiceHint = document.getElementById("voice-hint");
    const btnRecordVoice = document.getElementById("btn-record-voice");
    const btnUploadVoice = document.getElementById("btn-upload-voice");
    const btnToggleVoice = document.getElementById("btn-toggle-voice");
    const btnTestVoice = document.getElementById("btn-test-voice");
    const voiceFileInput = document.getElementById("voice-file-input");

    async function refreshVoiceStatus() {
        try {
            const res = await fetch("/api/voice-clone/status");
            if (!res.ok) return;
            const st = await res.json();
            if (voiceModeBadge) {
                if (st.active_mode === "cloned") {
                    voiceModeBadge.textContent = "Your Cloned Voice";
                    voiceModeBadge.style.color = "var(--status-green)";
                    voiceModeBadge.style.borderColor = "var(--status-green)";
                } else {
                    voiceModeBadge.textContent = "Piper Default";
                    voiceModeBadge.style.color = "var(--accent-cyan)";
                    voiceModeBadge.style.borderColor = "var(--border-glass)";
                }
            }
            if (voiceHint) {
                if (!st.engine_installed) {
                    voiceHint.textContent = "Voice cloning engine is installing... Piper default active meanwhile.";
                } else if (st.has_sample) {
                    voiceHint.textContent = st.active_mode === "cloned"
                        ? "Cloned voice active! Speak or test anytime."
                        : "Your voice sample is saved. Click 'Switch Voice' to activate.";
                } else {
                    voiceHint.textContent = "Read aloud for 8s or upload a clear audio clip to clone your voice.";
                }
            }
        } catch (e) {}
    }

    if (btnRecordVoice) {
        btnRecordVoice.addEventListener("click", async () => {
            const origText = btnRecordVoice.textContent;
            btnRecordVoice.disabled = true;
            if (voiceHint) {
                voiceHint.textContent = "Speak clearly now: 'Hey Kaku, systems are online. Open my workspace and tell me the time.'";
            }
            let secs = 8;
            const timer = setInterval(() => {
                secs--;
                btnRecordVoice.textContent = secs > 0 ? `🔴 Recording (${secs}s)...` : "⏳ Processing...";
            }, 1000);
            btnRecordVoice.textContent = "🔴 Recording (8s)...";

            try {
                const res = await fetch("/api/voice-clone/record", { method: "POST" });
                const data = await res.json();
                clearInterval(timer);
                if (data.ok) {
                    appendMessage("KAKU", "Voice sample captured! Switching to your cloned voice now.", "assistant-msg");
                } else {
                    appendMessage("KAKU", `Voice recording failed: ${data.error}`, "assistant-msg");
                }
            } catch (err) {
                clearInterval(timer);
                appendMessage("KAKU", `Voice recording error: ${err.message}`, "assistant-msg");
            } finally {
                btnRecordVoice.disabled = false;
                btnRecordVoice.textContent = origText;
                refreshVoiceStatus();
            }
        });
    }

    if (btnUploadVoice && voiceFileInput) {
        btnUploadVoice.addEventListener("click", () => voiceFileInput.click());
        voiceFileInput.addEventListener("change", () => {
            const file = voiceFileInput.files?.[0];
            if (!file) return;
            const reader = new FileReader();
            reader.onload = async () => {
                const b64 = String(reader.result).split(",")[1] || "";
                try {
                    const res = await fetch("/api/voice-clone/upload", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ filename: file.name, audio_b64: b64 })
                    });
                    const data = await res.json();
                    if (data.ok) {
                        appendMessage("KAKU", `Uploaded '${file.name}'. Your cloned voice is now active!`, "assistant-msg");
                    } else {
                        appendMessage("KAKU", `Upload failed: ${data.error}`, "assistant-msg");
                    }
                } catch (err) {
                    appendMessage("KAKU", `Upload error: ${err.message}`, "assistant-msg");
                } finally {
                    voiceFileInput.value = "";
                    refreshVoiceStatus();
                }
            };
            reader.readAsDataURL(file);
        });
    }

    if (btnToggleVoice) {
        btnToggleVoice.addEventListener("click", async () => {
            const isCloned = voiceModeBadge?.textContent?.includes("Cloned");
            const nextMode = isCloned ? "piper" : "cloned";
            try {
                const res = await fetch("/api/voice-clone/toggle", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ mode: nextMode })
                });
                const data = await res.json();
                if (!data.ok && data.error) {
                    appendMessage("KAKU", data.error, "assistant-msg");
                }
            } catch (e) {}
            refreshVoiceStatus();
        });
    }

    if (btnTestVoice) {
        btnTestVoice.addEventListener("click", async () => {
            btnTestVoice.disabled = true;
            try {
                const res = await fetch("/api/voice-clone/test", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ text: "Good evening. Kaku neural voice calibration is complete and online." })
                });
                const data = await res.json();
                if (!data.ok && data.error) {
                    appendMessage("KAKU", data.error, "assistant-msg");
                }
            } catch (e) {}
            btnTestVoice.disabled = false;
        });
    }

    refreshVoiceStatus();
    setInterval(refreshVoiceStatus, 8000);

    // 8. 5+1 Operational Mode Bar, Sidebar, & Per-Mode Workspace Views
    const valMode = document.getElementById("val-mode");
    const activeModeTitle = document.getElementById("active-mode-title");
    const modeDesc = document.getElementById("mode-desc");
    const permPills = document.getElementById("perm-pills");
    const modeButtons = document.querySelectorAll(".mode-btn[data-mode]");

    const panelLockdown = document.getElementById("panel-lockdown");
    const panelVoice = document.getElementById("panel-voice");
    const panelApps = document.getElementById("panel-apps");
    const panelStudio = document.getElementById("panel-studio");
    const panelAutopilot = document.getElementById("panel-autopilot");
    const panelRobotics = document.getElementById("panel-robotics");

    const modeModal = document.getElementById("mode-modal");
    const modalTitle = document.getElementById("modal-title");
    const modalBody = document.getElementById("modal-body");
    const modalCancel = document.getElementById("modal-cancel");
    const modalConfirm = document.getElementById("modal-confirm");
    let pendingModalMode = null;

    function applyModeUI(mode) {
        if (!mode) return;
        currentModeId = mode.id;
        if (valMode) valMode.textContent = mode.badge || `M${mode.id}`;
        if (activeModeTitle) activeModeTitle.textContent = mode.name;
        if (modeDesc) modeDesc.textContent = mode.description;

        if (permPills) {
            const flags = [
                ["Mic", mode.allow_mic],
                ["Speaker", mode.allow_speaker],
                ["Camera", mode.allow_camera],
                ["Apps", mode.allow_apps],
                ["Files", mode.allow_files],
                ["Auto-Pilot", mode.allow_autopilot],
                ["Robotics", mode.allow_robotics],
            ];
            permPills.innerHTML = flags
                .map(([label, on]) => `<span class="perm-pill ${on ? "on" : ""}">${on ? "✓" : "✕"} ${label}</span>`)
                .join("");
        }

        modeButtons.forEach((btn) => {
            btn.classList.toggle("active", Number(btn.dataset.mode) === mode.id);
        });

        // Show only the workspace panels relevant to the active mode
        if (panelLockdown) panelLockdown.style.display = mode.id === 1 ? "block" : "none";
        if (panelVoice) panelVoice.style.display = mode.id >= 2 ? "block" : "none";
        if (panelApps) panelApps.style.display = mode.id >= 3 ? "block" : "none";
        if (panelStudio) panelStudio.style.display = mode.id >= 4 ? "block" : "none";
        if (panelAutopilot) panelAutopilot.style.display = mode.id === 5 ? "block" : "none";
        if (panelRobotics) panelRobotics.style.display = mode.id === 6 ? "block" : "none";

        // Enforce Mode 1 hardware lockout in the UI
        if (btnMic) btnMic.disabled = !mode.allow_mic;
        if (btnRecordVoice) btnRecordVoice.disabled = !mode.allow_mic;
        if (btnTestVoice) btnTestVoice.disabled = !mode.allow_speaker;
        if (btnVoiceReply) {
            if (!mode.allow_speaker) {
                speakReplies = false;
                btnVoiceReply.classList.remove("active");
                btnVoiceReply.textContent = "🔒 Audio Locked (M1)";
                btnVoiceReply.disabled = true;
            } else {
                btnVoiceReply.disabled = false;
                btnVoiceReply.classList.toggle("active", speakReplies);
                btnVoiceReply.textContent = speakReplies ? "🔊 Voice On" : "🔇 Voice Muted";
            }
        }

        // Load mode-specific data
        if (mode.id >= 3) refreshRunningApps();
        if (mode.id >= 4) refreshStudioFiles("");
        if (mode.id === 6) refreshRoboticsStatus();
    }

    async function selectMode(modeId) {
        try {
            const res = await fetch("/api/modes/select", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ mode: modeId })
            });
            const data = await res.json();
            if (data.ok && data.active_mode) {
                applyModeUI(data.active_mode);
                appendMessage("KAKU", `Switched to ${data.active_mode.name}. ${data.active_mode.description}`, "assistant-msg");
                fetchTelemetry();
            } else if (data.error) {
                appendMessage("KAKU", `Mode switch error: ${data.error}`, "assistant-msg");
            }
        } catch (err) {
            appendMessage("KAKU", `Mode switch failed: ${err.message}`, "assistant-msg");
        }
    }

    async function fetchModeState() {
        try {
            const res = await fetch("/api/modes");
            if (res.ok) {
                const data = await res.json();
                applyModeUI(data.active_mode);
            }
        } catch (e) {}
    }

    modeButtons.forEach((btn) => {
        btn.addEventListener("click", () => {
            const modeId = Number(btn.dataset.mode);
            if (modeId === 5 && modeModal) {
                pendingModalMode = 5;
                modalTitle.textContent = "Activate Mode 5: Auto-Pilot (Minimum Usage)?";
                modalBody.textContent = "Mode 5 gives KAKU full autonomous PC & project execution access while you're busy. KAKU will still ask permission for web access and important/destructive actions.";
                modeModal.style.display = "flex";
                return;
            }
            if (modeId === 6 && modeModal) {
                pendingModalMode = 6;
                modalTitle.textContent = "Activate Mode 6: KAKU The Knight (Extremely Rare)?";
                modalBody.textContent = "Mode 6 (KAKU The Knight) is reserved for future physical robotics suit hardware. It will open the Telemetry HUD in E-STOP safety-interlocked standby.";
                modeModal.style.display = "flex";
                return;
            }
            selectMode(modeId);
        });
    });

    modalCancel?.addEventListener("click", () => {
        pendingModalMode = null;
        modeModal.style.display = "none";
    });
    modalConfirm?.addEventListener("click", () => {
        const chosen = pendingModalMode;
        pendingModalMode = null;
        modeModal.style.display = "none";
        if (chosen) selectMode(chosen);
    });

    // Mode 3+: App Operator helpers
    const quickOpenInput = document.getElementById("quick-open-input");
    const btnQuickOpen = document.getElementById("btn-quick-open");
    const runningAppsList = document.getElementById("running-apps-list");

    btnQuickOpen?.addEventListener("click", () => {
        const q = quickOpenInput?.value.trim();
        if (!q) return;
        userInput.value = `open ${q}`;
        quickOpenInput.value = "";
        chatForm.dispatchEvent(new Event("submit"));
    });

    async function refreshRunningApps() {
        if (!runningAppsList) return;
        try {
            const res = await fetch("/api/tools/apps");
            if (!res.ok) return;
            const data = await res.json();
            const apps = data.running || [];
            if (apps.length === 0) {
                runningAppsList.innerHTML = '<span class="app-badge">No visible apps</span>';
                return;
            }
            const seen = new Set();
            const chips = [];
            for (const a of apps) {
                if (!seen.has(a.name)) {
                    seen.add(a.name);
                    chips.push(`<span class="app-badge" title="${escapeHtml(a.title)}">${escapeHtml(a.name)}</span>`);
                }
                if (chips.length >= 12) break;
            }
            runningAppsList.innerHTML = chips.join("");
        } catch (e) {}
    }
    document.getElementById("btn-refresh-apps")?.addEventListener("click", refreshRunningApps);

    // Mode 4+: CSE AI/ML Studio & File Explorer helpers
    const studioFileList = document.getElementById("studio-file-list");
    const studioCurPath = document.getElementById("studio-cur-path");
    const studioFilePreview = document.getElementById("studio-file-preview");

    async function refreshStudioFiles(path) {
        if (!studioFileList) return;
        try {
            const res = await fetch(`/api/studio/files?path=${encodeURIComponent(path || "")}`);
            if (!res.ok) return;
            const data = await res.json();
            if (studioCurPath) studioCurPath.textContent = data.path || "projects/";
            const entries = data.entries || [];
            if (entries.length === 0) {
                studioFileList.innerHTML = '<div class="file-row">No project files yet — create one on the left!</div>';
                return;
            }
            studioFileList.innerHTML = "";
            if (path) {
                const upRow = document.createElement("div");
                upRow.className = "file-row";
                upRow.innerHTML = `<span>⬆️ .. (Projects Root)</span><span>DIR</span>`;
                upRow.addEventListener("click", () => refreshStudioFiles(""));
                studioFileList.appendChild(upRow);
            }
            entries.forEach((ent) => {
                const row = document.createElement("div");
                row.className = "file-row";
                row.innerHTML = `<span>${ent.is_dir ? "📁" : "📄"} ${escapeHtml(ent.name)}</span><span>${ent.is_dir ? "DIR" : ent.size_kb + " KB"}</span>`;
                row.addEventListener("click", async () => {
                    if (ent.is_dir) {
                        refreshStudioFiles(ent.path);
                    } else {
                        const r = await fetch(`/api/studio/read?path=${encodeURIComponent(ent.path)}`);
                        if (r.ok) {
                            const fdata = await r.json();
                            if (studioFilePreview) {
                                studioFilePreview.style.display = "block";
                                studioFilePreview.textContent = fdata.content || "";
                            }
                        }
                    }
                });
                studioFileList.appendChild(row);
            });
        } catch (e) {}
    }

    document.getElementById("btn-refresh-files")?.addEventListener("click", () => refreshStudioFiles(""));

    document.getElementById("btn-create-proj")?.addEventListener("click", async () => {
        const nameEl = document.getElementById("proj-name-input");
        const tplEl = document.getElementById("proj-tpl-select");
        const pname = nameEl?.value.trim();
        if (!pname) return;
        const res = await fetch("/api/studio/scaffold", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: pname, template: tplEl?.value || "ml_pipeline" })
        });
        const data = await res.json();
        if (data.ok) {
            appendMessage("KAKU", data.message, "assistant-msg");
            nameEl.value = "";
            refreshStudioFiles("");
        }
    });

    document.querySelectorAll(".study-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
            userInput.value = chip.dataset.prompt || "";
            chatForm.dispatchEvent(new Event("submit"));
        });
    });

    // Mode 5: Auto-Pilot task runner
    document.getElementById("btn-run-autopilot")?.addEventListener("click", () => {
        const el = document.getElementById("autopilot-task-input");
        const task = el?.value.trim();
        if (!task) return;
        userInput.value = task;
        el.value = "";
        chatForm.dispatchEvent(new Event("submit"));
    });

    // Mode 6: KAKU The Knight HUD
    async function refreshRoboticsStatus() {
        try {
            const res = await fetch("/api/robotics/status");
            if (!res.ok) return;
            const st = await res.json();
            const bus = document.getElementById("rob-bus");
            const armed = document.getElementById("rob-armed");
            const estop = document.getElementById("rob-estop");
            if (bus) bus.textContent = st.bus_connected ? "Online" : "Standby";
            if (armed) armed.textContent = st.armed ? "Armed" : "Disarmed";
            if (estop) estop.textContent = st.estop_engaged ? "E-STOP ON" : "Clear";
        } catch (e) {}
    }
    document.getElementById("btn-estop")?.addEventListener("click", async () => {
        const res = await fetch("/api/robotics/estop", { method: "POST" });
        const data = await res.json();
        if (data.ok) {
            appendMessage("KAKU", data.message, "assistant-msg");
            refreshRoboticsStatus();
        }
    });

    fetchModeState();
    setInterval(fetchModeState, 5000);
});
