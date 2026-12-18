// ==UserScript==
// @name         T4 Sniper v3 - Full (Force D + Mở Live 20 Máy + ARM)
// @namespace    local.t4sniper
// @version      3.2.1
// @description  Ép d= trên /verify, bắt room_id, ô nhập srv & forceD + lưu localStorage, Mở Live 20 máy + ARM.
// @match        *://*.junb.io.vn/*
// @match        *://junb.io.vn/*
// @run-at       document-start
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @grant        window.close
// @connect      *
// ==/UserScript==

(function () {
  'use strict';
  if (window.__T4V3__) return;
  window.__T4V3__ = true;

  const W = (typeof unsafeWindow !== 'undefined' && unsafeWindow) ? unsafeWindow : window;

  function normalizeSrv(raw) {
    let s = String(raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
    if (!/:\d+$/.test(s)) s += ':8080';
    return s;
  }

  const CFG = {
    srv: (function () {
      try {
        return normalizeSrv(localStorage.getItem('srv') || '192.168.1.111');
      } catch (e) { return 'http://192.168.1.111:8080'; }
    })(),
    forcedD: (function () {
      try {
        const raw = localStorage.getItem('forceD');
        return (raw && raw.trim()) ? raw.trim() : '8eb141e8f920feb7d29679d0337a3b43';
      } catch (e) { return '8eb141e8f920feb7d29679d0337a3b43'; }
    })(),
    leadMs: (function () {
      try {
        const raw = localStorage.getItem('t4_lead_ms');
        if (raw === null || raw === '') return 1000;
        const v = Number(raw);
        return Number.isFinite(v) ? v : 1000;
      } catch (e) { return 1000; }
    })(),
    minArmMs: 150,
    tickMs: 100,
    autoArm: false,
    autoArmAtMs: 6000
  };

  const S = {
    room: '',
    endMs: 0,
    session: '',
    armed: false,
    fired: false,
    cancelled: false,
    lastRemain: null,
    logLines: []
  };

  /* ------------------------------------------------------------------ 1. hook fetch */
  const origFetch = W.fetch;
  if (typeof origFetch === 'function') {
    W.fetch = function (input, init) {
      let urlStr = (input && input.url) ? input.url : String(input);
      const isVerify = urlStr.indexOf('/verify') !== -1;

      if (isVerify) {
        try {
          const u = new URL(urlStr, W.location.origin);
          u.searchParams.set('d', CFG.forcedD);
          const nu = u.toString();
          input = (input && input.url) ? new W.Request(nu, input) : nu;
          urlStr = nu;
        } catch (e) { }
      }

      const p = origFetch.call(this, input, init);

      if (isVerify && p && typeof p.then === 'function') {
        p.then(function (r) {
          if (!r || !r.ok) return;
          r.clone().json().then(function (d) {
            if (d && d.room_id) setRoom(d.room_id);
          }).catch(function () { });
        }).catch(function () { });
      }
      return p;
    };
  }

  function setRoom(id) {
    const v = String(id).trim();
    if (!v || v === S.room) return;
    S.room = v;
    if (elRoomInput) elRoomInput.value = v;
    log('room_id = ' + v);
    paint();
  }

  /* ------------------------------------------------------------------ 2. tiện ích */
  function log(s) {
    const line = new Date().toTimeString().slice(0, 8) + ' ' + s;
    S.logLines.push(line);
    if (S.logLines.length > 5) S.logLines.shift();
    try { console.log('[T4] ' + s); } catch (e) { }
    if (elLog) elLog.textContent = S.logLines.join('\n');
  }

  function getR() {
    try {
      const raw = new URLSearchParams(W.location.search).get('r');
      if (!raw) return null;
      const bin = atob(raw);
      let txt;
      try {
        txt = new TextDecoder().decode(Uint8Array.from(bin, c => c.charCodeAt(0)));
      } catch (e) {
        txt = decodeURIComponent(escape(bin));
      }
      return JSON.parse(txt);
    } catch (e) {
      return null;
    }
  }

  function remainMs() {
    const so = W._so || {};
    const off = Number(so.offset || 0);
    let delta = 0;
    try { delta = Number(JSON.parse(localStorage.getItem('delta_time') || '0')) || 0; } catch (e) { }
    return S.endMs - (Date.now() + off) + delta;
  }

  function clockSynced() {
    const so = W._so || {};
    return so.synced === true || so.status === 'connected';
  }

  function api(path, timeout) {
    return new Promise(function (resolve, reject) {
      if (!CFG.srv) { reject(new Error('no-srv')); return; }
      const url = CFG.srv + path;
      if (typeof GM_xmlhttpRequest === 'function') {
        GM_xmlhttpRequest({
          method: 'GET', url: url, timeout: timeout || 3000,
          onload: function (r) {
            let j = null;
            try { j = JSON.parse(r.responseText); } catch (e) { }
            resolve(j || { raw: r.responseText });
          },
          onerror: function () { reject(new Error('no-server')); },
          ontimeout: function () { reject(new Error('timeout')); }
        });
      } else {
        fetch(url, { cache: 'no-store', mode: 'cors' })
          .then(r => r.json()).then(resolve).catch(reject);
      }
    });
  }

  function checkServer() {
    if (!CFG.srv) { setStatus('Chưa nhập IP srv', '#f87171'); return; }
    setStatus('đang check srv…', '#94a3b8');
    api('/time').then(function (j) {
      const skew = (typeof j.now_ms === 'number') ? Math.round(Date.now() - j.now_ms) : null;
      setStatus(skew === null ? 'server OK' : 'server OK (lệch ' + skew + 'ms)', '#4ade80');
    }).catch(function () {
      setStatus('KHÔNG tới được server', '#f87171');
    });
  }

  /* ------------------------------------------------------------------ 3. panel */
  let elStatus, elRoomInput, elRemain, elLog, btnArm, elSrvInput, elDInput;

  function buildPanel() {
    if (document.getElementById('t4-panel')) return;
    const p = document.createElement('div');
    p.id = 't4-panel';
    p.style.cssText = [
      'position:fixed', 'left:14px', 'bottom:14px', 'z-index:2147483647',
      'background:rgba(10,16,28,.94)', 'color:#e2e8f0', 'padding:10px 12px',
      'border-radius:12px', 'font:12px/1.45 ui-monospace,Consolas,monospace',
      'box-shadow:0 8px 28px rgba(0,0,0,.45)', 'border:1px solid #1e3a5f',
      'min-width:265px', 'max-width:320px', 'backdrop-filter:blur(6px)'
    ].join(';');

    p.innerHTML =
      '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">' +
      '<b style="color:#38bdf8">⚡ T4 Sniper v3.2.1</b>' +
      '<span id="t4-status" style="color:#94a3b8">đang khởi động…</span></div>' +

      '<div style="display:flex;align-items:center;gap:5px;margin-bottom:6px">' +
      '<span style="color:#94a3b8;width:36px">srv:</span>' +
      '<input id="t4-srv-input" placeholder="192.168.1.111" ' +
      'style="flex:1;padding:3px 6px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#38bdf8;font-weight:700;font-size:12px">' +
      '<button id="t4-srv-save" style="padding:3px 8px;border:0;border-radius:5px;background:#334155;color:#fff;font-weight:700;cursor:pointer">Lưu</button>' +
      '</div>' +

      '<div style="display:flex;align-items:center;gap:5px;margin-bottom:6px">' +
      '<span style="color:#94a3b8;width:36px">d:</span>' +
      '<input id="t4-d-input" placeholder="forceD..." ' +
      'style="flex:1;padding:3px 6px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#a78bfa;font-weight:700;font-size:11px">' +
      '<button id="t4-d-save" style="padding:3px 8px;border:0;border-radius:5px;background:#334155;color:#fff;font-weight:700;cursor:pointer">Lưu</button>' +
      '</div>' +

      '<div style="display:flex;align-items:center;gap:5px;margin-bottom:6px">' +
      '<span style="color:#94a3b8;width:36px">room:</span>' +
      '<input id="t4-room-input" placeholder="Tự lấy hoặc dán tay..." ' +
      'style="flex:1;padding:3px 6px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#fbbf24;font-weight:700;font-size:12px">' +
      '</div>' +

      '<div style="display:flex;justify-content:space-between;align-items:center">' +
      '<span style="color:#94a3b8">còn lại:</span>' +
      '<b id="t4-remain" style="color:#4ade80;font-size:16px">—</b></div>' +

      '<button id="t4-open" style="width:100%;margin-top:8px;padding:7px;border:0;border-radius:7px;background:linear-gradient(135deg,#0ea5e9,#0284c7);color:#fff;font-weight:800;cursor:pointer">📺 Mở Live</button>' +

      '<div style="display:flex;gap:6px;margin-top:6px">' +
      '<button id="t4-arm" style="flex:1;padding:7px;border:0;border-radius:7px;background:linear-gradient(135deg,#22c55e,#15803d);color:#fff;font-weight:800;cursor:pointer">ARM</button>' +
      '<button id="t4-test" style="flex:0 0 60px;padding:7px;border:0;border-radius:7px;background:#2563eb;color:#fff;font-weight:700;cursor:pointer">Test</button>' +
      '<button id="t4-cancel" style="flex:0 0 60px;padding:7px;border:0;border-radius:7px;background:#475569;color:#fff;font-weight:700;cursor:pointer">Huỷ</button>' +
      '</div>' +
      '<div id="t4-log" style="margin-top:7px;color:#64748b;white-space:pre-wrap;font-size:11px;max-height:68px;overflow:hidden"></div>' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:4px;margin-top:6px">' +
      '<span style="color:#94a3b8">lead (sớm +):</span>' +
      '<div style="display:flex;align-items:center;gap:4px">' +
      '<button id="t4-lead-minus" style="padding:2px 8px;border:0;border-radius:4px;background:#334155;color:#fff;font-weight:700;cursor:pointer">-</button>' +
      '<input id="t4-lead-input" type="number" step="10" style="width:62px;padding:2px 4px;text-align:center;border-radius:4px;border:1px solid #334155;background:#1e293b;color:#38bdf8;font-weight:700;font-size:12px">' +
      '<button id="t4-lead-plus" style="padding:2px 8px;border:0;border-radius:4px;background:#334155;color:#fff;font-weight:700;cursor:pointer">+</button>' +
      '</div></div>';

    (document.body || document.documentElement).appendChild(p);

    elStatus = document.getElementById('t4-status');
    elSrvInput = document.getElementById('t4-srv-input');
    elDInput = document.getElementById('t4-d-input');
    elRoomInput = document.getElementById('t4-room-input');
    elRemain = document.getElementById('t4-remain');
    elLog = document.getElementById('t4-log');
    btnArm = document.getElementById('t4-arm');

    // Ô nhập IP server + lưu localStorage
    elSrvInput.value = CFG.srv.replace(/^http:\/\//i, '').replace(/:8080$/, '');
    function saveSrv() {
      const raw = elSrvInput.value.trim();
      const norm = normalizeSrv(raw);
      CFG.srv = norm;
      try { localStorage.setItem('srv', raw); } catch (e) { }
      log('srv = ' + (norm || '(trống)'));
      checkServer();
    }
    document.getElementById('t4-srv-save').addEventListener('click', saveSrv);
    elSrvInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') saveSrv();
    });

    // Ô nhập forceD + lưu localStorage
    elDInput.value = CFG.forcedD;
    function saveD() {
      const raw = elDInput.value.trim();
      if (!raw) { setStatus('forceD không được trống!', '#f87171'); return; }
      CFG.forcedD = raw;
      try { localStorage.setItem('forceD', raw); } catch (e) { }
      log('forceD = ' + raw.slice(0, 10) + '…');
      setStatus('Đã lưu forceD (F5 để áp dụng)', '#a78bfa');
    }
    document.getElementById('t4-d-save').addEventListener('click', saveD);
    elDInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') saveD();
    });

    if (S.room) elRoomInput.value = S.room;
    elRoomInput.addEventListener('input', function () {
      const m = elRoomInput.value.match(/\d{15,22}/);
      S.room = m ? m[0] : elRoomInput.value.trim();
    });

    document.getElementById('t4-open').addEventListener('click', function () {
      const rid = (S.room || elRoomInput.value || '').trim();
      if (!rid) { setStatus('Chưa có room_id!', '#f87171'); return; }
      api('/open?room=' + encodeURIComponent(rid))
        .then(() => { setStatus('Đã mở live!', '#38bdf8'); log('open room ' + rid); })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
    });

    btnArm.addEventListener('click', function () {
      S.cancelled = false;
      doArm();
    });
    document.getElementById('t4-test').addEventListener('click', function () {
      api('/tap?room=' + encodeURIComponent(S.room || ''))
        .then(() => setStatus('Test OK → xem log server', '#facc15'))
        .catch(() => setStatus('Server không trả lời', '#f87171'));
    });
    document.getElementById('t4-cancel').addEventListener('click', function () {
      S.cancelled = true;
      api('/cancel?session=' + encodeURIComponent(S.session || ''))
        .then(() => { S.armed = false; setStatus('Đã huỷ', '#94a3b8'); paint(); })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
    });

    const elLead = document.getElementById('t4-lead-input');
    function updateLead(val) {
      const n = Math.round(Number(val));
      if (!Number.isFinite(n)) return;
      CFG.leadMs = n;
      elLead.value = n;
      try { localStorage.setItem('t4_lead_ms', String(n)); } catch (e) { }
      log('leadMs = ' + n + 'ms');
    }
    elLead.value = CFG.leadMs;
    elLead.addEventListener('change', () => updateLead(elLead.value));
    document.getElementById('t4-lead-minus').addEventListener('click', () => updateLead(CFG.leadMs - 10));
    document.getElementById('t4-lead-plus').addEventListener('click', () => updateLead(CFG.leadMs + 10));
  }

  function setStatus(t, c) {
    if (!elStatus) return;
    elStatus.textContent = t;
    elStatus.style.color = c || '#94a3b8';
  }

  function paint() {
    if (elRemain) {
      elRemain.textContent = (S.lastRemain === null) ? '—' : (S.lastRemain / 1000).toFixed(2) + 's';
    }
    if (btnArm) {
      btnArm.textContent = S.fired ? 'ĐÃ BẮN' : (S.armed ? 'ĐÃ HẸN' : 'ARM');
      btnArm.style.background = S.fired ? 'linear-gradient(135deg,#64748b,#334155)'
        : (S.armed ? 'linear-gradient(135deg,#f59e0b,#b45309)'
          : 'linear-gradient(135deg,#22c55e,#15803d)');
    }
  }

  /* ------------------------------------------------------------------ 4. arm */
  function doArm() {
    if (S.fired) { setStatus('Phiên này đã bắn rồi', '#facc15'); return; }
    if (!S.endMs) { setStatus('Thiếu ?r=', '#f87171'); return; }
    if (!clockSynced()) { setStatus('Clock chưa sync — đợi 2-3s', '#f87171'); return; }

    const left = remainMs();
    if (left < 0) { setStatus('Đã qua mốc', '#f87171'); return; }

    const inMs = Math.round(left - CFG.leadMs);
    if (inMs <= CFG.minArmMs) {
      api('/tap?room=' + encodeURIComponent(S.room || ''))
        .then(() => { S.fired = true; markFired(); setStatus('Bắn ngay!', '#4ade80'); paint(); })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
      return;
    }

    setStatus('đang hẹn…', '#38bdf8');
    api('/arm?in_ms=' + inMs +
      '&lead_ms=' + CFG.leadMs +
      '&room=' + encodeURIComponent(S.room || '') +
      '&session=' + encodeURIComponent(S.session))
      .then(function (j) {
        if (!j || !j.ok) { setStatus('Server từ chối', '#f87171'); return; }
        S.armed = true;
        setStatus('ARMED +' + Math.round(j.in_ms) + 'ms', '#4ade80');
        log('arm ' + Math.round(j.in_ms) + 'ms');
        paint();
      })
      .catch(function () { setStatus('Không tới được server', '#f87171'); });
  }

  function firedKey() { return 't4_fired_' + S.session; }
  function markFired() { try { localStorage.setItem(firedKey(), '1'); } catch (e) { } }
  function wasFired() { try { return localStorage.getItem(firedKey()) === '1'; } catch (e) { return false; } }

  /* ------------------------------------------------------------------ 5. tick & start */
  function tick() {
    if (!S.endMs) return;
    const left = remainMs();
    S.lastRemain = left;
    paint();

    if (!S.fired && left <= 0 && S.armed) {
      S.fired = true; markFired();
      setStatus('Đã tới mốc — tự đóng sau 3s', '#4ade80');
      setTimeout(() => window.close(), 3000);
    }
    if (CFG.autoArm && !S.armed && !S.fired && !S.cancelled && left > 0 && left <= CFG.autoArmAtMs) {
      doArm();
    }
  }

  function start() {
    if (W.location.pathname.indexOf('/box-countdown/') === -1) return;
    const r = getR();
    if (!r || !r.end_time) return;

    S.endMs = new Date(r.end_time).getTime();
    S.session = String(S.endMs) + '-' + String(r.room || '');
    if (r.room) setRoom(r.room);
    S.fired = wasFired();

    buildPanel();
    paint();
    checkServer();

    setInterval(tick, CFG.tickMs);
    tick();
  }

  if (document.readyState === 'loading') {
    window.addEventListener('DOMContentLoaded', start, true);
  } else {
    start();
  }
})();
