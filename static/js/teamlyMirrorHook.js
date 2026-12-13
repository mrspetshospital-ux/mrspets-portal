// teamlyMirrorHook.js — Refuerzo opcional fire-and-forget para el espejo de turnos del portal -> Margarette
// Nunca bloquea el render del chat ni modifica el flujo del Comité Volturi.
// El backend deduplica por (message_id + role) frente a TeamilyMirrorMiddleware.
(function () {
  if (typeof window === 'undefined') return;
  window.TeamilyMirror = {
    mirrorTurn: function (opts) {
      try {
        if (!opts || !opts.data) return;
        const payload = {
          userText: String(opts.userText || ''),
          sessionId: String(opts.sessionId || ''),
          data: {
            message_id: opts.data.message_id || opts.data.correlation_id || '',
            correlation_id: opts.data.correlation_id || opts.data.message_id || '',
            reply: opts.data.reply || opts.data.response_text || '',
            session_id: opts.data.session_id || opts.sessionId || '',
            thread_id: opts.data.thread_id || '',
            user_id: opts.data.user_id || null,
            display_name: opts.data.display_name || null,
            verified: Boolean(opts.data.verified)
          }
        };
        fetch('/api/v1/teamily/mirror/turn', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
          keepalive: true
        }).catch(function () {});
      } catch (e) {}
    }
  };
})();
