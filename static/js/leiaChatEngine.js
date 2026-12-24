/**
 * Mrs. Pets - Leia Multimodal Conversational Chat Engine (Orquestador Central)
 * 
 * Widget flotante conversacional multimodal con adaptación por roles (Cliente vs Staff),
 * validación estricta client-side de archivos (Imágenes 8MB, Audios 25MB, Docs 10MB),
 * doble validación de seguridad (Clave de Staff 'nicole'),
 * despacho asíncrono no bloqueante hacia Make.com y Teamly API,
 * y enrutamiento hacia Archivo Muerto Digital (1 Año Fiscal) y NAS Local.
 */

(function (window) {
    'use strict';

    const FILE_LIMITS = {
        image: {
            maxBytes: 8 * 1024 * 1024, // 8 MB
            extensions: ['png', 'jpg', 'jpeg', 'webp'],
            label: 'Imágenes (PNG, JPEG, WEBP - Máx 8 MB)'
        },
        audio: {
            maxBytes: 25 * 1024 * 1024, // 25 MB
            extensions: ['mp3', 'm4a', 'wav'],
            label: 'Audios / Notas de Voz (MP3, M4A, WAV - Máx 25 MB)'
        },
        document: {
            maxBytes: 10 * 1024 * 1024, // 10 MB
            extensions: ['pdf', 'doc', 'docx'],
            label: 'Documentos / Facturas (PDF, DOCX - Máx 10 MB)'
        }
    };

    const LeiaChatEngine = {
        isOpen: false,
        isTyping: false,
        messages: [],
        pendingFile: null,

        init() {
            this.injectWidgetDOM();
            this.setupEventListeners();
            this.loadInitialGreeting();
            this.updateRoleView();
            if (typeof console !== 'undefined' && console.log) {
                console.log('[LeiaChatEngine] Widget conversacional multimodal inicializado con éxito.');
            }
        },

        isStaffActive() {
            if (window.mrsPetsArch && typeof window.mrsPetsArch.isStaffMode === 'function') {
                return window.mrsPetsArch.isStaffMode();
            }
            if (window.RBACMiddleware && typeof window.RBACMiddleware.isStaffOrAdmin === 'function') {
                return window.RBACMiddleware.isStaffOrAdmin();
            }
            if (window.AuthEngine && window.AuthEngine.currentUser) {
                const role = String(window.AuthEngine.currentUser.role || '').toLowerCase();
                return role === 'admin' || role === 'staff' || role === 'veterinario' || role === 'groomer';
            }
            return false;
        },

        getCurrentClientContext() {
            // En modo Staff o Visitante NUNCA se utiliza contexto de cliente
            if (this.isStaffActive()) return null;
            if (window.authEngine && (window.authEngine.userRole === 'visitor' || window.authEngine.userRole === 'guest')) {
                return null;
            }

            const isClient = (window.authEngine && window.authEngine.userRole === 'client' && window.authEngine.isAuthenticated) &&
                             ((typeof sessionStorage !== 'undefined' && sessionStorage.getItem('mrs_pets_client_authenticated') === 'true') ||
                              (typeof localStorage !== 'undefined' && localStorage.getItem('mrs_pets_auth_role') === 'client'));

            if (!isClient) return null;

            const petId = (window.authEngine && window.authEngine.currentVipPetId) ||
                          (typeof localStorage !== 'undefined' && localStorage.getItem('mrs_pets_active_vip_patient_id'));
            if (!petId) return null;

            let patient = null;
            if (window.authEngine && typeof window.authEngine.getPatientById === 'function') {
                patient = window.authEngine.getPatientById(petId);
            }
            if (!patient && window.adminEngine && Array.isArray(window.adminEngine.patientsStatus)) {
                patient = window.adminEngine.patientsStatus.find(p => p.id === petId);
            }
            if (!patient && window.petStatusEngine && Array.isArray(window.petStatusEngine.pets)) {
                patient = window.petStatusEngine.pets.find(p => p.id === petId);
            }

            let rawOwner = (patient && (patient.owner || patient.ownerName)) ||
                           (window.authEngine && window.authEngine.userName) ||
                           (typeof localStorage !== 'undefined' && localStorage.getItem('mrs_pets_active_customer_name')) ||
                           '';

            if (!rawOwner) return null;

            let cleanOwner = rawOwner.split('(')[0].replace(/Tutor de .*/i, '').trim();

            let tutorHonorific = cleanOwner;
            const normOwner = cleanOwner.toLowerCase();
            if (normOwner.includes('dalybel') || normOwner.includes('dalibel') || normOwner.includes('talibel')) {
                tutorHonorific = 'Sra. Dalibel';
            } else if (normOwner.includes('sofia') || normOwner.includes('sofía')) {
                tutorHonorific = 'Sofía Rodríguez';
            } else if (normOwner.includes('dra.') || normOwner.includes('dr.')) {
                tutorHonorific = cleanOwner;
            } else if (cleanOwner) {
                tutorHonorific = `Sra. ${cleanOwner.split(' ')[0]}`;
            }

            let petName = (patient && (patient.name || patient.petName)) || 'Consentido';
            let petHonorific = 'princesa';
            const normPet = petName.toLowerCase();
            if (normPet.includes('thor') || normPet.includes('buddy') || normPet.includes('max') || normPet.includes('rudy') || normPet.includes('carlos')) {
                petHonorific = 'príncipe';
            }

            return {
                isClient: true,
                petId: petId,
                petName: petName,
                petHonorific: petHonorific,
                tutorHonorific: tutorHonorific,
                ownerName: cleanOwner,
                patient: patient
            };
        },

        getCurrentUser() {
            if (this.isStaffActive()) {
                let staffName = 'Sr. Harryt Luzardo';
                let staffRole = 'admin';
                if (window.authEngine && window.authEngine.userName) {
                    staffName = window.authEngine.userName;
                    staffRole = window.authEngine.userRole || 'admin';
                } else if (window.AuthEngine && window.AuthEngine.currentUser) {
                    staffName = window.AuthEngine.currentUser.name || window.AuthEngine.currentUser.username || 'Sr. Harryt Luzardo';
                    staffRole = window.AuthEngine.currentUser.role || 'admin';
                } else {
                    const savedStaff = (localStorage.getItem('mrs_pets_admin_user') || '').toLowerCase();
                    if (savedStaff.includes('dalybell')) {
                        staffName = 'Dalybell Ramírez Montilla';
                    } else {
                        staffName = 'Sr. Harryt Luzardo';
                    }
                }
                return { name: staffName, role: staffRole, isStaff: true };
            }

            const client = this.getCurrentClientContext();
            if (client) {
                return {
                    name: client.tutorHonorific,
                    role: 'client',
                    petName: client.petName,
                    phone: client.patient ? (client.patient.ownerPhone || client.patient.phone || '') : ''
                };
            }
            if (window.AuthEngine && window.AuthEngine.currentUser) {
                return window.AuthEngine.currentUser;
            }
            return { name: 'Visitante VIP', role: 'guest' };
        },

        injectWidgetDOM() {
            if (document.getElementById('leia-multimodal-chat-container')) return;

            const container = document.createElement('div');
            container.id = 'leia-multimodal-chat-container';
            container.innerHTML = `
                <!-- BOTÓN FLOTANTE DISCRETO (FAB: LEIA SEARCH) -->
                <button type="button" id="leia-chat-fab" class="leia-chat-fab" onclick="window.LeiaChatEngine.toggleChat();" title="Leia Search 🔍 • Asistencia & Consultas del Equipo" style="display:none !important;">
                    <img src="assets/leia_avatar.jpg" alt="Leia Avatar" class="leia-fab-avatar">
                    <span class="leia-fab-online-dot"></span>
                    <span class="leia-fab-badge-text">Leia Search 🔍</span>
                </button>

                <!-- VENTANA CONVERSACIONAL SILENT LUXURY -->
                <div id="leia-chat-drawer" class="leia-chat-drawer" style="display:none;">
                    <!-- Cabecera del Chat -->
                    <div class="leia-chat-header">
                        <div class="leia-header-info">
                            <div class="leia-header-avatar-wrap">
                                <img src="assets/leia_avatar.jpg" alt="Leia" class="leia-header-avatar">
                                <span class="leia-header-status-dot"></span>
                            </div>
                            <div>
                                <h4 class="leia-header-title" style="color:#ffffff !important;">Leia 🎀</h4>
                                <span class="leia-header-role" id="leia-header-role-badge">Asistencia & Consultas del Equipo</span>
                            </div>
                        </div>
                        <div class="leia-header-actions">
                            <button type="button" class="btn-leia-icon" onclick="window.LeiaChatEngine.toggleChat();" title="Minimizar">─</button>
                            <button type="button" class="btn-leia-icon" onclick="window.LeiaChatEngine.toggleChat();" title="Cerrar">&times;</button>
                        </div>
                    </div>

                    <!-- Overlay de Interacción por Voz Natural (Estilo Gemini Live) -->
                    <div class="voice-interaction-overlay" id="drawer-voice-overlay" style="display:none;">
                        <div class="pulse-ring"></div>
                        <p id="drawer-voice-status" style="color:#fff; font-size:0.95rem; margin-bottom:14px; font-weight:600;">Escuchando de manera natural...</p>
                        <button type="button" class="stop-voice-btn" onclick="window.LeiaChatEngine.stopVoiceInteraction();">Finalizar audio</button>
                    </div>

                    <!-- Feed de Mensajes de Búsqueda Profunda -->
                    <div id="leia-search-chat-messages" class="leia-chat-messages" style="color:#ffffff !important;">
                        <!-- Mensajes inyectados dinámicamente -->
                    </div>

                    <!-- Indicador de Escribiendo... -->
                    <div id="leia-typing-indicator" class="leia-typing-indicator" style="display:none;">
                        <span class="typing-text">Leia está respondiendo...</span>
                        <div class="typing-dots">
                            <span></span><span></span><span></span>
                        </div>
                    </div>

                    <!-- Área de Previsualización de Adjunto -->
                    <div id="leia-attachment-preview-box" class="leia-attachment-preview-box" style="display:none;">
                        <div class="preview-file-info">
                            <span id="leia-preview-icon" class="preview-icon">📎</span>
                            <div class="preview-meta">
                                <strong id="leia-preview-name" class="preview-name" style="color:#ffffff !important;">archivo.pdf</strong>
                                <small id="leia-preview-size" class="preview-size" style="color:#cbd5e1 !important;">0 KB</small>
                            </div>
                        </div>
                        <button type="button" class="btn-remove-attachment" onclick="window.LeiaChatEngine.clearAttachment();" title="Quitar archivo">&times;</button>
                    </div>

                    <!-- Formulario de Entrada y Adjuntos -->
                    <form id="leia-chat-input-form" class="leia-chat-input-form" onsubmit="event.preventDefault(); window.LeiaChatEngine.handleSendMessage();">
                        <div class="leia-input-toolbar">
                            <button type="button" class="btn-toolbar-attach" onclick="if(window.adminEngine && window.adminEngine.isEnterpriseAuthenticated && typeof window.adminEngine.openLargeCalendarModal === 'function'){window.adminEngine.openLargeCalendarModal();}else{window.LeiaChatEngine.sendUserQuickText('📅 Deseo hacer una reserva');}" style="background:rgba(16,185,129,0.15); border:1.5px solid #10B981; color:#34D399 !important; font-weight:800;" title="Deseo hacer una reserva">
                                📅 <span class="btn-label-desktop">Deseo una reserva</span>
                            </button>
                            <button type="button" class="btn-toolbar-attach" onclick="document.getElementById('leia-input-image').click();" title="Subir o Tomar Foto (Cámara / Galería)">
                                📷 <span class="btn-label-desktop">Foto</span>
                            </button>
                            <button type="button" class="btn-toolbar-attach" onclick="window.LeiaChatEngine.startVoiceInteraction();" title="Hablar de manera natural / Conversación por Voz">
                                🎙️ <span class="btn-label-desktop">Audio</span>
                            </button>
                            <button type="button" class="btn-toolbar-attach" onclick="document.getElementById('leia-input-doc').click();" title="Subir Factura o Documento (máx 10MB)">
                                📄 <span class="btn-label-desktop">Doc</span>
                            </button>
                        </div>

                        <div class="leia-input-row">
                            <input type="text" id="leia-chat-text-input" class="leia-chat-text-input" placeholder="Buscar productos, precios BCV, procedimientos o directivas..." autocomplete="off">
                            <button type="submit" id="btn-leia-send" class="btn-leia-send" title="Buscar">
                                🔍
                            </button>
                        </div>

                        <!-- Inputs de archivo ocultos con validación de tipo y captura directa -->
                        <input type="file" id="leia-input-image" accept=".png,.jpg,.jpeg,.webp,image/*" capture="environment" style="display:none;" onchange="window.LeiaChatEngine.handleFileSelected(event, 'image')">
                        <input type="file" id="leia-input-audio" accept=".mp3,.m4a,.wav,audio/*" style="display:none;" onchange="window.LeiaChatEngine.handleFileSelected(event, 'audio')">
                        <input type="file" id="leia-input-doc" accept=".pdf,.doc,.docx,.txt" style="display:none;" onchange="window.LeiaChatEngine.handleFileSelected(event, 'document')">
                    </form>
                </div>

                <!-- MODAL DE DOBLE VALIDACIÓN: CLAVE DE STAFF (SECURITY CHALLENGE) -->
                <div id="staff-control-key-modal" class="luxury-modal" style="display:none;">
                    <div class="luxury-modal-content max-w-450">
                        <div class="luxury-modal-header">
                            <h3 class="modal-title"><span class="text-gold">🔒</span> Validación de Seguridad Staff</h3>
                            <button type="button" class="modal-close-btn" onclick="window.LeiaChatEngine.closeStaffKeyModal();">&times;</button>
                        </div>
                        <div class="luxury-modal-body">
                            <p style="font-size:0.85rem; color:#2C2C2E; line-height:1.5; margin-bottom:14px;">
                                Estás a punto de procesar una carga de archivo administrativo / nota de voz gerencial hacia <strong>Teamly</strong> y <strong>Archivo Muerto Digital</strong>.
                            </p>
                            <div class="form-group-luxury">
                                <label for="staff-control-key-input" class="form-label-luxury">
                                    Introduce tu Clave de Control Personal (ej. "nicole"):
                                </label>
                                <input type="password" id="staff-control-key-input" class="input-luxury" style="background:#FBFBFD; border:1.5px solid #D4AF37; border-radius:10px; padding:10px 14px;" placeholder="Clave de control staff..." autocomplete="off">
                                <span id="staff-key-error-msg" style="display:none; color:#DC2626; font-size:0.75rem; font-weight:800; margin-top:4px;"></span>
                            </div>
                            <div class="modal-footer-luxury mt-3" style="display:flex; justify-content:flex-end; gap:10px;">
                                <button type="button" class="btn-luxury-secondary" onclick="window.LeiaChatEngine.closeStaffKeyModal();">Cancelar</button>
                                <button type="button" class="btn-luxury-primary" onclick="window.LeiaChatEngine.verifyStaffKeyAndProceed();">
                                    ✓ Autorizar y Sincronizar
                                </button>
                            </div>
                        </div>
                    </div>
                </div>
            `;

            document.body.appendChild(container);
            this.updateRoleView();
        },

        setupEventListeners() {
            // Sincronizar rol y recargar saludo cuando cambia el estado de auth o perfil VIP
            window.addEventListener('auth_state_changed', () => {
                this.updateRoleView();
                if (this.messages.length <= 1) {
                    this.loadInitialGreeting(true);
                }
            });
            window.addEventListener('vip_profile_selected', () => {
                this.updateRoleView();
                this.loadInitialGreeting(true);
            });
        },

        toggleChat() {
            this.isOpen = !this.isOpen;
            const drawer = document.getElementById('leia-chat-drawer');
            const fab = document.getElementById('leia-chat-fab');

            if (drawer) {
                drawer.style.display = this.isOpen ? 'flex' : 'none';
                if (this.isOpen) {
                    // Si el chat solo tiene el saludo inicial y se identificó un cliente, refrescar
                    if (this.messages.length <= 1) {
                        const client = this.getCurrentClientContext();
                        const firstMsg = this.messages[0] ? this.messages[0].text : '';
                        if (client && !firstMsg.includes(client.tutorHonorific)) {
                            this.loadInitialGreeting(true);
                        }
                    }
                    this.updateRoleView();
                    this.scrollToBottom();
                    const input = document.getElementById('leia-chat-text-input');
                    if (input) setTimeout(() => input.focus(), 150);
                }
            }
            if (fab) {
                fab.classList.toggle('active', this.isOpen);
            }
        },

        updateRoleView() {
            const roleBadge = document.getElementById('leia-header-role-badge');
            const isStaff = this.isStaffActive();
            const client = this.getCurrentClientContext();
            const user = this.getCurrentUser();
            const fab = document.getElementById('leia-chat-fab');

            // En modo Cliente: el Alert Search (fab) se oculta para que SOLO exista el avatar circular
            // En modo Staff: el Alert Search (fab) se muestra como herramienta de búsqueda del equipo
            if (fab) {
                fab.style.setProperty('display', isStaff ? 'flex' : 'none', 'important');
            }

            if (roleBadge) {
                if (isStaff) {
                    roleBadge.innerHTML = `<span class="badge-role-staff">👑 Staff Oficial (${user.name})</span>`;
                } else if (client) {
                    roleBadge.innerHTML = `<span class="badge-role-client" style="color:#fef08a !important; font-weight:800;">👑 Tutor VIP: ${client.tutorHonorific} (${client.petName})</span>`;
                } else {
                    roleBadge.innerHTML = `<span class="badge-role-visitor" style="color:#cbd5e1 !important; font-weight:700;">🐾 Visitante • Concierge VIP Mrs. Pets</span>`;
                }
            }
        },

        loadInitialGreeting(force = false) {
            if (this.messages.length > 0 && !force) return;

            const isStaff = this.isStaffActive();
            const client = this.getCurrentClientContext();
            const user = this.getCurrentUser();

            if (force) {
                this.messages = [];
            }

            if (client) {
                this.lastActivePetName = client.petName;
                this.tutorName = client.tutorHonorific;

                const petHonor = (client.petHonorific && client.petHonorific.toLowerCase().includes('princesa')) ? 'su princesa' : 'su príncipe';
                const petAddress = `${petHonor} ${client.petName}`;

                this.addMessage({
                    sender: 'leia',
                    engine: 'teamily',
                    text: `¡Hola! Soy **Leia 🎀**. ¿Cómo está hoy ${petAddress}? 🐾✨\n\n¿En qué puedo orientarle hoy, ${client.tutorHonorific}?`,
                    timestamp: new Date()
                });
            } else if (isStaff) {
                this.addMessage({
                    sender: 'leia',
                    engine: 'teamily',
                    text: `¡Hola **${user.name}**! Le saluda **Leia 🎀** (Atención y Planta).\n\nQuedo a su disposición para coordinaciones o instrucciones operativas. ¿En qué podemos avanzar hoy?`,
                    timestamp: new Date()
                });
            } else {
                this.addMessage({
                    sender: 'leia',
                    engine: 'teamily',
                    text: `¡Hola! Soy **Leia 🎀**, de **Mrs. Pets** ✨🐾.\n\nEstoy a su completa disposición para orientarle con calidez. ¿Con quién tengo el gusto de conversar y en qué puedo apoyarle hoy?`,
                    timestamp: new Date()
                });
            }
        },

        addMessage(msg) {
            this.messages.push(msg);
            this.renderMessages();
            this.scrollToBottom();
        },

        renderMessages() {
            const container = document.getElementById('leia-search-chat-messages') || document.getElementById('leia-chat-messages');
            if (!container) return;

            container.innerHTML = this.messages.map(m => {
                const isLeia = m.sender === 'leia';
                const timeStr = new Date(m.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

                // Regla estricta exclusiva del Avatar:
                // Teamily responde en blanco (#FFFFFF), Gemini responde en amarillo (#FDE047)
                const isGemini = isLeia && (
                    m.engine === 'gemini' || 
                    (m.model_used && String(m.model_used).toLowerCase().includes('gemini')) ||
                    m.engineColor === 'yellow'
                );
                const textColor = isLeia ? (isGemini ? '#FDE047' : '#FFFFFF') : '#FFFFFF';
                const strongColor = isLeia ? (isGemini ? '#FEF08A' : '#FFFFFF') : '#FEF08A';
                const emColor = isLeia ? (isGemini ? '#FEF08A' : '#E2E8F0') : '#E2E8F0';
                const engineClass = isLeia ? (isGemini ? 'engine-gemini' : 'engine-teamily') : '';
                const bubbleBorder = isLeia 
                    ? (isGemini ? '1.5px solid rgba(250, 204, 21, 0.65)' : '1.5px solid rgba(212, 175, 55, 0.45)') 
                    : '1.5px solid rgba(16, 185, 129, 0.5)';

                // Bloque 3: Sanitización de respuesta visible en frontend
                let cleanText = (m.text || '')
                    .replace(/\[(?:CONTEXTO|HILO|DIRECTIVA|TASK|IDENTITY_DIRECTIVE|SEGURIDAD|SESIÓN|EXPEDIENTE)[^\]]*\]/gi, '')
                    .replace(/(?:Thread\s*ID|Hilo|thread_id|thread)\s*:\s*[^\n\r]+/gi, '')
                    .replace(/(?:Agent\s*Run\s*ID|Run\s*ID|run_id|runId|Run)\s*:\s*[`\w\-_]+/gi, '')
                    .replace(/\(Run:\s*[`\w\-_]+\)/gi, '')
                    .replace(/(?:Task\s*card|Card|task_id)\s*:\s*[^\n\r]+/gi, '')
                    .trim();

                // Formateo de markdown respetando el color del motor correspondiente
                let formattedText = cleanText
                    .replace(/\*\*(.*?)\*\*/g, `<strong style="color:${strongColor} !important;">$1</strong>`)
                    .replace(/\*(.*?)\*/g, `<em style="color:${emColor} !important;">$1</em>`)
                    .replace(/\n/g, '<br>');

                let attachmentHtml = '';
                if (m.attachment) {
                    attachmentHtml = `
                        <div class="chat-attachment-pill">
                            <span class="attach-icon">${m.attachment.icon}</span>
                            <div class="attach-meta">
                                <strong style="color:#ffffff !important;">${m.attachment.name}</strong>
                                <small style="color:#cbd5e1 !important;">${m.attachment.size}</small>
                            </div>
                        </div>
                    `;
                }

                let buttonsHtml = '';
                if (Array.isArray(m.buttons) && m.buttons.length > 0) {
                    buttonsHtml = `
                        <div style="display:flex; flex-wrap:wrap; gap:6px; margin-top:8px;">
                            ${m.buttons.map(b => `<button type="button" class="btn btn-sm" style="background:#070a11; border:1px solid #D4AF37; color:#fef08a !important; font-size:0.75rem; border-radius:12px; padding:4px 10px; cursor:pointer; font-weight:700;" onclick="window.LeiaChatEngine.sendUserQuickText('${b.replace(/'/g, "\\'")}')">${b}</button>`).join('')}
                        </div>
                    `;
                }

                return `
                    <div class="chat-bubble-row ${isLeia ? 'leia-row' : 'user-row'}">
                        ${isLeia ? '<img src="assets/leia_avatar.jpg" alt="Leia" class="bubble-avatar">' : ''}
                        <div class="chat-bubble ${isLeia ? ('leia-bubble ' + engineClass) : 'user-bubble'}" style="color:${textColor} !important; border:${bubbleBorder} !important;">
                            <div class="bubble-content" style="color:${textColor} !important;">${formattedText}</div>
                            ${attachmentHtml}
                            ${buttonsHtml}
                            ${(isLeia && m.engine === 'teamily' && !m.isFallback) ? `<div style="margin-top:6px;"><button type="button" class="btn-voice-leia" onclick="window.LeiaChatEngine.playVoice(this)" data-text="${encodeURIComponent(m.text)}" style="background: rgba(212,175,55,0.18); border: 1px solid rgba(212,175,55,0.4); color: #fef08a !important; border-radius: 6px; padding: 2px 7px; font-size: 0.68rem; cursor: pointer; font-weight: 700; display: inline-flex; align-items: center; gap: 4px;">🔊 Escuchar (ElevenLabs)</button></div>` : ''}
                            <div style="display:flex; justify-content:${isLeia ? 'space-between' : 'flex-end'}; align-items:center; margin-top:6px;">
                                ${isLeia ? `<span class="leia-engine-indicator" style="font-size:0.65rem; font-weight:700; color:${isGemini ? '#FDE047' : '#FFFFFF'}; opacity:0.85;">${isGemini ? '⚡ Gemini' : '🛡️ Teamily'}</span>` : ''}
                                <span class="bubble-time" style="color:#cbd5e1 !important; margin-top:0;">${timeStr}</span>
                            </div>
                        </div>
                    </div>
                `;
            }).join('');
        },

        async playVoice(btnEl) {
            const rawText = decodeURIComponent(btnEl.getAttribute('data-text') || '');
            const clean = rawText.replace(/[*_#`]/g, '').trim();
            if (!clean) return;

            const prevHtml = btnEl.innerHTML;
            btnEl.innerHTML = '⏳ Generando audio ElevenLabs...';
            btnEl.disabled = true;

            try {
                const res = await fetch('/api/v1/voice/tts', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        text: clean,
                        agent_id: 'leia'
                    })
                });

                const contentType = res.headers.get('content-type') || '';
                if (res.ok && contentType.includes('audio')) {
                    const blob = await res.blob();
                    const url = URL.createObjectURL(blob);
                    const audio = new Audio(url);

                    btnEl.innerHTML = '🔊 Reproduciendo ElevenLabs...';

                    audio.onended = () => {
                        btnEl.innerHTML = prevHtml;
                        btnEl.disabled = false;
                        URL.revokeObjectURL(url);
                    };
                    audio.onerror = () => {
                        btnEl.innerHTML = prevHtml;
                        btnEl.disabled = false;
                    };

                    await audio.play();
                    return;
                }
            } catch (e) {
                console.warn('[LeiaChatEngine] Error reproduciendo voz ElevenLabs:', e);
            }

            btnEl.innerHTML = prevHtml;
            btnEl.disabled = false;
        },

        sendUserQuickText(text) {
            const input = document.getElementById('leia-chat-text-input');
            if (input) input.value = text;
            this.dispatchMessage(text);
        },

        scrollToBottom() {
            const container = document.getElementById('leia-chat-messages');
            if (container) {
                setTimeout(() => {
                    container.scrollTop = container.scrollHeight;
                }, 50);
            }
        },

        showTypingIndicator(show) {
            this.isTyping = show;
            const el = document.getElementById('leia-typing-indicator');
            if (el) {
                el.style.display = show ? 'flex' : 'none';
            }
            if (show) this.scrollToBottom();
        },

        /**
         * Validación estricta Client-Side de archivos multimodales
         */
        handleFileSelected(event, fileCategory) {
            const file = event.target.files[0];
            if (!file) return;

            const limits = FILE_LIMITS[fileCategory];
            if (!limits) return;

            // 1. Validar extensión
            const ext = file.name.split('.').pop().toLowerCase();
            if (!limits.extensions.includes(ext)) {
                alert(`Formato de archivo no permitido (.${ext}).\n\nFormatos admitidos: ${limits.extensions.join(', ').toUpperCase()}`);
                event.target.value = '';
                return;
            }

            // 2. Validar tamaño estricto
            if (file.size > limits.maxBytes) {
                const maxMb = Math.round(limits.maxBytes / (1024 * 1024));
                const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
                alert(`⚠️ Archivo excede el límite permitido.\n\nTamaño del archivo: ${sizeMb} MB\nLímite máximo para ${fileCategory.toUpperCase()}: ${maxMb} MB.`);
                event.target.value = '';
                return;
            }

            // Guardar adjunto temporalmente para visualización
            const sizeStr = (file.size / (1024 * 1024)).toFixed(2) + ' MB';
            const iconMap = { image: '🖼️', audio: '🎙️', document: '📄' };

            this.pendingFile = {
                fileObj: file,
                category: fileCategory,
                name: file.name,
                size: sizeStr,
                icon: iconMap[fileCategory] || '📎'
            };

            this.showAttachmentPreview();
        },

        showAttachmentPreview() {
            const box = document.getElementById('leia-attachment-preview-box');
            const icon = document.getElementById('leia-preview-icon');
            const name = document.getElementById('leia-preview-name');
            const size = document.getElementById('leia-preview-size');

            if (box && this.pendingFile) {
                icon.textContent = this.pendingFile.icon;
                name.textContent = this.pendingFile.name;
                size.textContent = this.pendingFile.size;
                box.style.display = 'flex';
            }
        },

        clearAttachment() {
            this.pendingFile = null;
            const box = document.getElementById('leia-attachment-preview-box');
            if (box) box.style.display = 'none';

            // Limpiar inputs
            ['leia-input-image', 'leia-input-audio', 'leia-input-doc'].forEach(id => {
                const el = document.getElementById(id);
                if (el) el.value = '';
            });
        },

        _pickRecorderMimeType() {
            if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
                return '';
            }
            const candidates = [
                'audio/webm;codecs=opus',
                'audio/webm',
                'audio/mp4',
                'audio/ogg;codecs=opus',
                'audio/ogg'
            ];
            for (let i = 0; i < candidates.length; i++) {
                try {
                    if (MediaRecorder.isTypeSupported(candidates[i])) return candidates[i];
                } catch (e) {}
            }
            return '';
        },

        _blobToBase64(blob) {
            return new Promise((resolve, reject) => {
                try {
                    const reader = new FileReader();
                    reader.onloadend = () => {
                        const res = String(reader.result || '');
                        const idx = res.indexOf(',');
                        resolve(idx >= 0 ? res.slice(idx + 1) : res);
                    };
                    reader.onerror = reject;
                    reader.readAsDataURL(blob);
                } catch (e) {
                    reject(e);
                }
            });
        },

        async _transcribeAudioBlob(blob, mimeType) {
            const b64 = await this._blobToBase64(blob);
            const res = await fetch('/api/v1/voice/stt', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    audio_base64: b64,
                    mime_type: mimeType || (blob && blob.type) || 'audio/webm'
                })
            });
            if (!res.ok) return { ok: false, text: '' };
            const data = await res.json();
            return { ok: true, text: String((data && data.text) || '').trim(), provider: data && data.provider };
        },

        _cleanupVoiceResources() {
            if (this._voiceTimerInterval) {
                clearInterval(this._voiceTimerInterval);
                this._voiceTimerInterval = null;
            }
            if (this._mediaStream) {
                try {
                    this._mediaStream.getTracks().forEach(t => { try { t.stop(); } catch (e) {} });
                } catch (e) {}
                this._mediaStream = null;
            }
        },

        async startVoiceInteraction() {
            const overlay = document.getElementById('drawer-voice-overlay');
            const statusEl = document.getElementById('drawer-voice-status');

            if (overlay) overlay.style.display = 'flex';
            if (statusEl) statusEl.textContent = 'Solicitando acceso al micrófono...';

            this._isListening = true;
            this._voiceStopping = false;
            this._voiceTranscript = '';
            this._voiceError = null;
            this._audioChunks = [];
            this._recorderMimeType = '';
            this._mediaRecorder = null;
            this._voiceStartedAt = Date.now();
            this._cleanupVoiceResources();

            // 1. Grabación REAL de audio con MediaRecorder (funciona en iOS Safari, Chrome iOS, Android y Desktop)
            const hasMediaRec = (
                typeof navigator !== 'undefined' &&
                navigator.mediaDevices &&
                typeof navigator.mediaDevices.getUserMedia === 'function' &&
                typeof MediaRecorder !== 'undefined'
            );

            if (hasMediaRec) {
                try {
                    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                    // Si el usuario ya presionó cancelar/finalizar mientras otorgaba permisos
                    if (!this._isListening) {
                        stream.getTracks().forEach(t => { try { t.stop(); } catch (e) {} });
                        return;
                    }
                    this._mediaStream = stream;
                    const chosenMime = this._pickRecorderMimeType();
                    this._recorderMimeType = chosenMime || 'audio/webm';
                    const rec = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
                    rec.ondataavailable = (ev) => {
                        if (ev && ev.data && ev.data.size > 0) {
                            this._audioChunks.push(ev.data);
                        }
                    };
                    this._mediaRecorder = rec;
                    rec.start(250);

                    const updateTimer = () => {
                        if (!this._isListening || !statusEl) return;
                        if (this._voiceTranscript) return;
                        const secs = Math.max(0, Math.floor((Date.now() - this._voiceStartedAt) / 1000));
                        const mm = String(Math.floor(secs / 60)).padStart(2, '0');
                        const ss = String(secs % 60).padStart(2, '0');
                        statusEl.textContent = `🔴 Grabando audio... ${mm}:${ss}`;
                    };
                    updateTimer();
                    this._voiceTimerInterval = setInterval(updateTimer, 500);
                } catch (errMic) {
                    const errName = (errMic && errMic.name) ? errMic.name : '';
                    console.warn('[Leia Voice] getUserMedia error:', errMic);
                    if (errName === 'NotAllowedError' || errName === 'PermissionDeniedError') {
                        this._voiceError = 'permission';
                        if (statusEl) statusEl.textContent = '⚠️ Permiso de micrófono denegado. Habilítalo en tu navegador.';
                    } else if (errName === 'NotFoundError' || errName === 'DevicesNotFoundError') {
                        this._voiceError = 'no-mic';
                        if (statusEl) statusEl.textContent = '⚠️ No se detectó micrófono disponible en tu dispositivo.';
                    }
                }
            }

            // 2. Acelerador opcional: Web Speech API en paralelo (si existe en el navegador y no falló el permiso)
            const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
            if (SpeechRecognition && this._voiceError !== 'permission' && this._voiceError !== 'no-mic') {
                try {
                    if (this._recognition) {
                        try { this._recognition.abort(); } catch (e) {}
                        this._recognition = null;
                    }
                    const recognition = new SpeechRecognition();
                    recognition.lang = 'es-VE';
                    recognition.continuous = false;
                    recognition.interimResults = true;

                    recognition.onresult = (event) => {
                        let finalPart = '';
                        let interimPart = '';
                        for (let i = 0; i < event.results.length; i++) {
                            const res = event.results[i];
                            const seg = (res && res[0] && res[0].transcript) ? res[0].transcript : '';
                            if (res.isFinal) {
                                finalPart += seg + ' ';
                            } else {
                                interimPart += seg;
                            }
                        }
                        const transcript = (finalPart + interimPart).replace(/\s+/g, ' ').trim();
                        if (transcript) {
                            this._voiceTranscript = transcript;
                            if (statusEl) statusEl.textContent = `"${transcript}"`;
                        }
                    };

                    recognition.onerror = (e) => {
                        const errCode = (e && e.error) ? e.error : 'unknown';
                        console.warn('[Leia Voice SpeechRecognition]', errCode);
                        if (!this._mediaRecorder && (errCode === 'not-allowed' || errCode === 'service-not-allowed')) {
                            this._voiceError = 'permission';
                            if (statusEl) statusEl.textContent = '⚠️ Permiso de micrófono denegado.';
                        }
                    };

                    this._recognition = recognition;
                    recognition.start();
                    if (!this._mediaRecorder && statusEl) {
                        statusEl.textContent = '🔴 Escuchando...';
                    }
                } catch (e) {
                    console.warn('[Leia Voice] SpeechRecognition init error:', e);
                }
            } else if (!this._mediaRecorder && !this._voiceError) {
                this._voiceError = 'unsupported';
                if (statusEl) {
                    statusEl.textContent = '⚠️ Tu navegador no permite grabar audio en esta pestaña. Usa Chrome/Safari o escribe tu consulta.';
                }
            }
        },

        async stopVoiceInteraction() {
            if (this._voiceStopping) return;
            this._voiceStopping = true;
            this._isListening = false;

            const overlay = document.getElementById('drawer-voice-overlay');
            if (overlay) overlay.style.display = 'none';

            // 1. Detener SpeechRecognition (con breve espera por si llega último resultado)
            const recognition = this._recognition;
            this._recognition = null;
            if (recognition) {
                await new Promise((resolve) => {
                    let done = false;
                    const fin = () => { if (!done) { done = true; resolve(); } };
                    recognition.onend = fin;
                    try { recognition.stop(); } catch (e) { fin(); return; }
                    setTimeout(fin, 250);
                });
            }

            // 2. Detener MediaRecorder y recolectar Blob real de audio
            const recorder = this._mediaRecorder;
            this._mediaRecorder = null;
            let audioBlob = null;
            const recMime = this._recorderMimeType || 'audio/webm';

            if (recorder && recorder.state !== 'inactive') {
                await new Promise((resolve) => {
                    let done = false;
                    const fin = () => { if (!done) { done = true; resolve(); } };
                    recorder.onstop = fin;
                    try { recorder.stop(); } catch (e) { fin(); return; }
                    setTimeout(fin, 800);
                });
            }
            if (this._audioChunks && this._audioChunks.length > 0) {
                const blobMime = (recorder && recorder.mimeType) || recMime || 'audio/webm';
                audioBlob = new Blob(this._audioChunks, { type: blobMime });
            }
            this._audioChunks = [];
            this._cleanupVoiceResources();

            let spoken = (this._voiceTranscript || '').trim();
            const voiceErr = this._voiceError;
            this._voiceTranscript = '';
            this._voiceError = null;
            this._voiceStopping = false;

            // 3. Si SpeechRecognition no dio texto (ej. iPhone/Safari/móvil) pero SÍ grabamos audio real -> transcribir en servidor (/api/v1/voice/stt)
            if (!spoken && audioBlob && audioBlob.size >= 256) {
                this.showTypingIndicator(true);
                try {
                    const sttRes = await this._transcribeAudioBlob(audioBlob, audioBlob.type || recMime);
                    if (sttRes && sttRes.text) {
                        spoken = sttRes.text;
                    }
                } catch (errStt) {
                    console.warn('[Leia Voice STT error]', errStt);
                } finally {
                    this.showTypingIndicator(false);
                }
            }

            if (spoken) {
                this.addMessage({
                    sender: 'user',
                    text: `🎙️ ${spoken}`,
                    attachment: null,
                    timestamp: new Date()
                });
                // Enviar la transcripción real al backend (/api/v1/leia/chat)
                this.generateAssistantReply(spoken);
                return;
            }

            // Sin audio inteligible: aviso honesto sin simular respuesta del asistente
            let notice = '🎙️ No se captó voz audible en la grabación. Habla cerca del micrófono durante 2–3 segundos antes de pulsar Finalizar audio, o escribe tu consulta.';
            if (voiceErr === 'permission') {
                notice = '🎙️ El micrófono no tiene permiso en este navegador. Habilita el acceso al micrófono para hablar con Leia o escribe tu mensaje.';
            } else if (voiceErr === 'unsupported') {
                notice = '🎙️ Este navegador no permite grabación de audio en vivo. Usa Chrome/Safari o escribe tu consulta directamente.';
            } else if (voiceErr === 'no-mic') {
                notice = '🎙️ No se detectó micrófono activo en tu dispositivo. Escribe tu consulta y te atiendo al instante.';
            }
            this.addMessage({
                sender: 'system',
                text: notice,
                timestamp: new Date()
            });
        },

        /**
         * Manejo del envío de mensaje
         */
        handleSendMessage() {
            const input = document.getElementById('leia-chat-text-input');
            const text = input ? input.value.trim() : '';

            if (!text && !this.pendingFile) return;

            const isStaff = this.isStaffActive();

            // Si es Staff y está subiendo un archivo administrativo o audio de reunión, requerir Clave de Control
            if (isStaff && this.pendingFile && (this.pendingFile.category === 'audio' || this.pendingFile.category === 'document')) {
                this.openStaffKeyModal();
                return;
            }

            // Procesamiento normal
            this.dispatchMessage(text, null);
        },

        openStaffKeyModal() {
            const modal = document.getElementById('staff-control-key-modal');
            const input = document.getElementById('staff-control-key-input');
            const err = document.getElementById('staff-key-error-msg');

            if (modal) {
                if (input) input.value = '';
                if (err) err.style.display = 'none';
                modal.style.display = 'flex';
                if (input) setTimeout(() => input.focus(), 150);
            }
        },

        closeStaffKeyModal() {
            const modal = document.getElementById('staff-control-key-modal');
            if (modal) modal.style.display = 'none';
        },

        async verifyStaffKeyAndProceed() {
            const input = document.getElementById('staff-control-key-input');
            const err = document.getElementById('staff-key-error-msg');
            const key = input ? input.value.trim().toLowerCase() : '';

            if (!key) {
                if (err) {
                    err.textContent = 'Por favor ingrese la clave de control gerencial.';
                    err.style.display = 'block';
                }
                return;
            }

            try {
                const resp = await fetch('/api/auth/verify-control-key', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ key: key })
                });
                const res = await resp.json();
                if (!resp.ok || !res.valid) {
                    if (err) {
                        err.textContent = 'Clave de control incorrecta. Acceso gerencial denegado.';
                        err.style.display = 'block';
                    }
                    return;
                }
            } catch (e) {
                if (err) {
                    err.textContent = 'Error al validar credencial con el servidor.';
                    err.style.display = 'block';
                }
                return;
            }

            this.closeStaffKeyModal();

            const textInput = document.getElementById('leia-chat-text-input');
            const text = textInput ? textInput.value.trim() : '';
            this.dispatchMessage(text, key);
        },

        dispatchMessage(text, staffControlKey) {
            const currentAttachment = this.pendingFile;
            const input = document.getElementById('leia-chat-text-input');
            if (input) input.value = '';
            this.clearAttachment();

            // Agregar mensaje del usuario al chat
            this.addMessage({
                sender: 'user',
                text: text || (currentAttachment ? `[Archivo Adjunto: ${currentAttachment.name}]` : ''),
                attachment: currentAttachment ? { name: currentAttachment.name, size: currentAttachment.size, icon: currentAttachment.icon } : null,
                timestamp: new Date()
            });

            this.showTypingIndicator(true);

            const isStaff = this.isStaffActive();
            const user = this.getCurrentUser();

            // Respuesta no bloqueante inmediata
            setTimeout(() => {
                this.showTypingIndicator(false);

                if (currentAttachment && isStaff) {
                    // Flujo Staff Multimodal
                    if (currentAttachment.category === 'audio') {
                        this.addMessage({
                            sender: 'leia',
                            text: `⚡ **Procesando en segundo plano...**\n\n• Audio de reunión recibido (*${currentAttachment.name}*).\n• Clave de control validada: \`${staffControlKey}\`.\n• Extrayendo actas y generando tareas en **Teamly**.\n• Destino de archivo: **Archivo Muerto Digital (1 Año Fiscal)** con enrutamiento al Servidor NAS Local (\`192.168.1.100\`).`,
                            timestamp: new Date()
                        });

                        // Disparar integración con Teamly
                        if (window.TeamlyEngine) {
                            window.TeamlyEngine.createManagementTask({
                                title: text || 'Acta de Reunión Operativa',
                                actionItems: text || 'Revisión y distribución de turnos de grooming y clínica.',
                                audioName: currentAttachment.name,
                                staffUser: user.name,
                                staffControlKey: staffControlKey,
                                fileSize: currentAttachment.size,
                                nasRouting: true
                            });
                        }
                    } else if (currentAttachment.category === 'document') {
                        this.addMessage({
                            sender: 'leia',
                            text: `⚡ **Documento Fiscal Sincronizado en Segundo Plano**\n\n• Archivo: *${currentAttachment.name}* (${currentAttachment.size}).\n• Clasificación: **Rama Administrativa Permanente** (Google Drive Fiscal / SENIAT).\n• Trazabilidad inmutable generada con clave autorizada.`,
                            timestamp: new Date()
                        });

                        if (window.TeamlyEngine) {
                            window.TeamlyEngine.recordAuditLog({
                                staffUser: user.name,
                                fileType: 'Factura / Documento Fiscal',
                                fileName: currentAttachment.name,
                                purpose: 'Auditoría Fiscal SENIAT/SEDEMAT',
                                lifecycle: 'PERMANENT_FISCAL',
                                storageDestination: 'GOOGLE_DRIVE_FISCAL',
                                teamlySync: true,
                                status: 'CUSTODIA_PERMANENTE'
                            });
                        }
                    } else {
                        this.addMessage({
                            sender: 'leia',
                            text: `🖼️ **Imagen Recibida:** He indexado la imagen *${currentAttachment.name}* para control visual de producto/paciente.`,
                            timestamp: new Date()
                        });
                    }
                } else {
                    // Flujo Conversacional Estándar / Visitante
                    this.generateAssistantReply(text);
                }
            }, 800);
        },

        async generateAssistantReply(userText) {
            const isStaff = this.isStaffActive();
            const user = this.getCurrentUser();
            const savedGov = localStorage.getItem('mrspets_governance_config');
            let storedGov = {};
            try { storedGov = savedGov ? JSON.parse(savedGov) : {}; } catch(e){}
            const primaryEngine = (window.agentStudio && window.agentStudio.primaryEngine) || storedGov.primaryEngine || 'teamily';
            const rawTimeout = (window.agentStudio && window.agentStudio.failoverTimeoutSeconds) || storedGov.failoverTimeout || 45;
            const timeoutSec = Math.max(Number(rawTimeout) || 45, 45);
            const messageId = 'MSG-' + Date.now() + '-' + Math.random().toString(36).substring(2, 8);
            const activeApprovalMode = (window.adminEngine && window.adminEngine.aiApprovalMode) || localStorage.getItem('mrs_pets_ai_approval_mode') || 'manual';

            this.showTypingIndicator(true);

            let replyObtained = null;
            let engineUsed = 'teamily';
            let modelUsed = null;

            // 1. CANAL PRINCIPAL: AVATAR / TEAMILEY LIVE API (Aislamiento por sesión)
            try {
                const abortCtrl = new AbortController();
                const timeoutId = setTimeout(() => abortCtrl.abort(), (timeoutSec + 15) * 1000);
                const chatSessionId = this.currentSessionId || ('sess_' + Math.random().toString(36).substring(2, 9));

                // BLOQUE 2.2: Obtener credencial firmada desde el servidor a partir de la sesión autenticada
                let avatarToken = null;
                try {
                    const tokRes = await fetch('/api/session/avatar-token', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json' }
                    });
                    if (tokRes.ok) {
                        const tokData = await tokRes.json();
                        avatarToken = tokData.token;
                    }
                } catch (_eTok) {}

                // BLOQUE 2.1: El body contiene ÚNICAMENTE el mensaje del usuario y metadatos conversacionales.
                // La identidad verificada (staff o cliente) la resuelve y emite exclusivamente el backend
                // tras validar la cookie firmada __Host-mp_session / JWT del servidor.
                const payload = {
                    message: userText,
                    input: userText,
                    prompt: userText,
                    agent_id: 'margaret',
                    agent_slug: 'margaret',
                    sessionId: chatSessionId,
                    thread_id: chatSessionId,
                    language: 'es'
                };

                const reqHeaders = {
                    'Content-Type': 'application/json',
                    'x-message-id': messageId
                };
                if (avatarToken) {
                    reqHeaders['Authorization'] = 'Bearer ' + avatarToken;
                    reqHeaders['X-MP-Session'] = avatarToken;
                }

                const res = await fetch('/api/v1/leia/chat', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: reqHeaders,
                    body: JSON.stringify(payload),
                    signal: abortCtrl.signal
                });
                clearTimeout(timeoutId);

                if (res.ok) {
                    const data = await res.json();

                    // ESPEJO AL COMITÉ — fire-and-forget, no bloquea el render (deduplicado en servidor)
                    if (window.TeamilyMirror && typeof window.TeamilyMirror.mirrorTurn === 'function') {
                        window.TeamilyMirror.mirrorTurn({ userText: userText, data: data, sessionId: chatSessionId });
                    }

                    const rawReply = (typeof data.response_text === 'object' && data.response_text.text)
                        ? data.response_text.text
                        : (data.response_text || data.reply || (data.output && data.output.text));

                    const isPureRawMsgReceipt = String(rawReply).trim().startsWith('{"serverMsgID"') || String(rawReply).trim().startsWith('{"msgID"');
                    if (rawReply && !isPureRawMsgReceipt && String(rawReply).trim().length > 0) {
                        replyObtained = rawReply;
                        const isGem = Boolean(
                            data.failover_triggered || 
                            data.active_channel === 'gemini' || 
                            (data.model_used && String(data.model_used).toLowerCase().includes('gemini'))
                        );
                        engineUsed = isGem ? 'gemini' : 'teamily';
                        modelUsed = data.model_used || (isGem ? 'gemini-3.8-flash' : 'teamily-margaret');
                    }

                    if (data && data.booking && (data.booking.codigo || data.booking.id)) {
                        const bkState = String(data.booking.estado || '').toLowerCase();
                        const isCancelled = Boolean(data.booking.cancelled) || bkState === 'cancelada';
                        const isAutoConfirmed = !isCancelled && (bkState === 'confirmada' || Boolean(data.booking.rescheduled));
                        if (isCancelled) {
                            if (window.liveNotificationEngine && typeof window.liveNotificationEngine.evaluateForLocalView === 'function') {
                                window.liveNotificationEngine.evaluateForLocalView({
                                    id: `AUTO-CANC-${data.booking.codigo || data.booking.id}-${data.booking.date || ''}-${data.booking.time || ''}`,
                                    type: 'RESERVATION_CANCELLED',
                                    payload: data.booking,
                                    _server_scoped: true
                                });
                            }
                        } else if (isAutoConfirmed) {
                            // Aprobación automática o reprogramación: mostrar screen pop de confirmación al cliente de inmediato
                            // (con deduplicación lógica por código+fecha+hora para evitar doble banner cuando llegue el poll del servidor)
                            if (window.liveNotificationEngine && typeof window.liveNotificationEngine.evaluateForLocalView === 'function') {
                                window.liveNotificationEngine.evaluateForLocalView({
                                    id: `AUTO-CONF-${data.booking.codigo || data.booking.id}-${data.booking.date || ''}-${data.booking.time || ''}`,
                                    type: 'RESERVATION_APPROVED',
                                    payload: data.booking,
                                    _server_scoped: true
                                });
                            }
                        } else if (window.adminEngine && typeof window.adminEngine.addPendingAppointment === 'function') {
                            window.adminEngine.addPendingAppointment(data.booking);
                        }
                        if (window.adminEngine && typeof window.adminEngine.loadLiveAgenda === 'function') {
                            window.adminEngine.loadLiveAgenda(true);
                        }
                    }
                }
            } catch (teamilyErr) {
                console.warn('[AvatarChatEngine] Teamily superó timeout o falló:', teamilyErr);
            }

            // C.1 & C.2 & G.3: Desactivación estricta de fallback generativo en el cliente.
            // Ante fallo o timeout de Teamily, no producir conversación sintética con Gemini.
            // Se emite un aviso neutro de indisponibilidad del sistema.
            if (!replyObtained) {
                replyObtained = '🐾 **Canal de Atención Mrs. Pets:**\n\nEn este momento el servicio de atención automatizada no se encuentra disponible. Para no hacerle esperar, escríbanos directamente por WhatsApp al [+58 414-6799510](https://wa.me/584146799510) o visítenos en sucursal en **Avenida 2 El Milagro**. Nuestro personal le atenderá de inmediato.';
                engineUsed = 'fallback';
                modelUsed = 'fallback-sistema';
            }

            this.showTypingIndicator(false);

            if (replyObtained) {
                const lowerUser = (userText || '').toLowerCase();
                const isBookingContext = lowerUser.includes('reserva') || lowerUser.includes('cita') || 
                                        lowerUser.includes('turno') || lowerUser.includes('agendar') || 
                                        lowerUser.includes('horario') || lowerUser.includes('baño') || 
                                        lowerUser.includes('grooming') || lowerUser.includes('clinica') ||
                                        lowerUser.includes('hotel');
                let dynamicButtons = null;
                if (isBookingContext) {
                    dynamicButtons = [
                        '✂️ Cita Grooming Spa',
                        '🩺 Consulta Veterinaria',
                        '🏨 Suite Hotel VIP 5★',
                        '📅 Ver Disponibilidad'
                    ];
                }

                this.addMessage({
                    sender: (engineUsed === 'fallback' ? 'system' : 'leia'),
                    text: replyObtained,
                    buttons: dynamicButtons,
                    engine: engineUsed,
                    model_used: modelUsed,
                    isFallback: (engineUsed === 'fallback'),
                    timestamp: new Date()
                });
            } else {
                this.addMessage({
                    sender: 'system',
                    text: '🐾 **Canal de Atención Mrs. Pets:**\n\nEn este momento no puedo completar tu consulta. Para no hacerte esperar, escríbenos directamente por WhatsApp al [+58 414-6799510](https://wa.me/584146799510) o visítanos en sucursal en **Avenida 2 El Milagro** — te atendemos de inmediato. Tu princesa o príncipe no se queda sin atención. ✨🐾',
                    buttons: ['💬 Contactar por WhatsApp', '📍 Ver Sucursal El Milagro', '✂️ Catálogo de Servicios'],
                    timestamp: new Date()
                });
            }
        }
    };

    window.LeiaChatEngine = LeiaChatEngine;

})(window);
