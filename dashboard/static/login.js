// ULTRON — Intelligent AI Desktop Assistant (login.js)
// Developed and maintained by Nithish (https://github.com/Nithish598/astra)
// ── Auto-reconnect with stored device token ──────────────────────────────
    (async function() {
      const devTok = localStorage.getItem('ultron_device_token') || localStorage.getItem('jarvis_device_token');
      if (!devTok) return;
      document.getElementById('reconnecting').style.display = 'block';
      try {
        const r = await fetch('/api/device-login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ device_token: devTok }),
        });
        const d = await r.json();
        if (d.ok && d.token) {
          sessionStorage.setItem('ultron_key', d.key);
          sessionStorage.setItem('ultron_token', d.token);
          sessionStorage.setItem('jarvis_key', d.key);
          sessionStorage.setItem('jarvis_token', d.token);
          location.replace('/');
          return;
        }
      } catch (_) {}
      localStorage.removeItem('ultron_device_token');
      localStorage.removeItem('jarvis_device_token');
      document.getElementById('reconnecting').style.display = 'none';
    })();

    const inp = document.getElementById('key');
    inp.focus();

    inp.addEventListener('input', () => {
      inp.value = inp.value.toUpperCase().replace(/[^A-Z2-9]/g, '');
      if (inp.value.length === 6) doLogin();
    });
    inp.addEventListener('keydown', e => { if (e.key === 'Enter') doLogin(); });

    async function doLogin() {
      const key = inp.value.trim();
      if (key.length < 6) { shake(); return; }
      let data;
      try {
        const r = await fetch('/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pin: key })
        });
        data = await r.json();
      } catch (e) {
        document.getElementById('err').textContent = 'CONNECTION FAILED — CHECK WORKSTATION IP';
        shake(); return;
      }
      if (data.ok && data.token) {
        sessionStorage.setItem('ultron_key', key);
        sessionStorage.setItem('ultron_token', data.token);
        sessionStorage.setItem('jarvis_key', key);
        sessionStorage.setItem('jarvis_token', data.token);
        location.href = '/';
      } else {
        inp.value = '';
        inp.focus();
        document.getElementById('err').textContent = 'INVALID OR EXPIRED CIPHER KEY';
        shake();
      }
    }

    function shake() {
      const c = document.getElementById('card');
      c.classList.remove('shake');
      void c.offsetWidth;
      c.classList.add('shake');
    }

    function copyOrigin() {
      const origin = location.origin;
      if (navigator.clipboard) {
        navigator.clipboard.writeText(origin).then(() => {
          const btn = document.querySelector('.copy-btn');
          btn.textContent = '✓ URL Copied!';
          setTimeout(() => { btn.textContent = 'Copy Workstation URL'; }, 2000);
        });
      }
    }
