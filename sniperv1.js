// ==UserScript==
// @name         T4 Sniper v4 - Full (Force D + Mở Live + ARM + Tính Xu)
// @namespace    local.t4sniper
// @version      4.0.0
// @description  Ép d= trên /verify, bắt room_id, tính xu & tổng xu từ modal, UI lớn phủ màn hình, Mở Live + ARM.
// @match        *://*.junb.io.vn/*
// @match        *://junb.io.vn/*
// @run-at       document-start
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        unsafeWindow
// @grant        window.close
// @connect      *
// ==/UserScript==

(function () {
  'use strict';
  if (window.__T4V3__) return;
  window.__T4V3__ = true;

  const W = (typeof unsafeWindow !== 'undefined' && unsafeWindow) ? unsafeWindow : window;

  const KEY_SRV = 'srv';
  const KEY_D = 'forceD';
  const KEY_LEAD = 't4_lead_ms';
  const KEY_LAST_COINS = 't4_last_coins';
  const KEY_TOTAL_COINS = 't4_total_coins';
  const KEY_LAST_STATUS = 't4_last_status';

  const KEY_MINI_POS = 't4_mini_pos';

  function lsGet(k, fallback) {
    try {
      const v = localStorage.getItem(k);
      if (v !== null && v !== '') return v;
    } catch (e) { }
    try {
      if (typeof GM_getValue === 'function') {
        const gv = GM_getValue(k, null);
        if (gv !== null && gv !== undefined && gv !== '') return String(gv);
      }
    } catch (e) { }
    return fallback;
  }

  function lsSet(k, v) {
    const s = String(v);
    try { localStorage.setItem(k, s); } catch (e) { }
    try {
      if (typeof GM_setValue === 'function') GM_setValue(k, s);
    } catch (e) { }
  }

  function normalizeSrv(raw) {
    let s = String(raw || '').trim().replace(/\/+$/, '');
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
    if (!/:\d+$/.test(s)) s += ':8080';
    return s;
  }

  function parseCoins(text) {
    const cleaned = String(text || '').replace(/[^\d]/g, '');
    const n = parseInt(cleaned, 10);
    return Number.isFinite(n) ? n : 0;
  }

  const CFG = {
    srvRaw: String(lsGet(KEY_SRV, '') || '').trim(),
    srv: normalizeSrv(lsGet(KEY_SRV, '')),
    forcedD: String(lsGet(KEY_D, '') || '').trim(),
    leadMs: (function () {
      const raw = lsGet(KEY_LEAD, '');
      if (raw === '') return 1000;
      const v = Number(raw);
      return Number.isFinite(v) ? v : 1000;
    })(),
    minArmMs: 150,
    tickMs: 100,
    autoArm: true,
    autoArmAtMs: 6000
  };

  const S = {
    room: '',
    endMs: 0,
    session: '',
    armed: false,
    fired: false,
    cancelled: false,
    rewardCaptured: false,
    lastRemain: null,
    lastCoins: parseCoins(lsGet(KEY_LAST_COINS, '0')),
    totalCoins: parseCoins(lsGet(KEY_TOTAL_COINS, '0')),
    lastRewardStatus: String(lsGet(KEY_LAST_STATUS, '') || ''),
    logLines: []
  };

  /* ------------------------------------------------------------------ 1. hook fetch */
  const origFetch = W.fetch;
  if (typeof origFetch === 'function') {
    W.fetch = function (input, init) {
      let urlStr = (input && input.url) ? input.url : String(input);
      const isVerify = urlStr.indexOf('/verify') !== -1;

      if (isVerify && CFG.forcedD) {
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
    log('room_id = ' + v);
    paint();
  }

  /* ------------------------------------------------------------------ 2. tiện ích */
  function log(s) {
    const line = new Date().toTimeString().slice(0, 8) + ' ' + s;
    S.logLines.push(line);
    if (S.logLines.length > 6) S.logLines.shift();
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

  /* ------------------------------------------------------------------ 3. lấy xu từ reward modal */
  function rewardedKey() { return 't4_rewarded_' + S.session; }
  function wasRewarded() { return lsGet(rewardedKey(), '') === '1'; }
  function markRewarded() { lsSet(rewardedKey(), '1'); }

  function isModalVisible(el) {
    if (!el) return false;
    try {
      const st = W.getComputedStyle(el);
      return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
    } catch (e) {
      return el.style && el.style.display && el.style.display !== 'none';
    }
  }

  function recordReward(coins, statusText, source) {
    if (S.rewardCaptured) return;
    if (S.session && wasRewarded()) {
      S.rewardCaptured = true;
      paint();
      return;
    }
    const c = Math.max(0, Math.round(Number(coins) || 0));
    S.rewardCaptured = true;
    S.lastCoins = c;
    S.totalCoins = Math.max(0, S.totalCoins + c);
    S.lastRewardStatus = String(statusText || (c > 0 ? ('+' + c + ' XU') : '0 XU'));

    lsSet(KEY_LAST_COINS, S.lastCoins);
    lsSet(KEY_TOTAL_COINS, S.totalCoins);
    lsSet(KEY_LAST_STATUS, S.lastRewardStatus);
    if (S.session) markRewarded();

    log('XU [' + source + ']: +' + c + ' | TỔNG: ' + S.totalCoins);
    paint();
  }

  function checkRewardModal() {
    if (S.rewardCaptured) return true;

    const mOk = document.getElementById('rewardModal_success');
    if (isModalVisible(mOk)) {
      const elAmt = document.getElementById('coins_received') || mOk.querySelector('.amount');
      const elSt = document.getElementById('success_status') || mOk.querySelector('.money');
      const coins = parseCoins(elAmt ? elAmt.textContent : '0');
      const stText = elSt ? elSt.textContent.trim() : '';
      recordReward(coins, stText, 'win');
      return true;
    }

    const mFail = document.getElementById('rewardModal_failed');
    if (isModalVisible(mFail)) {
      const elAmt = mFail.querySelector('.amount');
      const elSt = mFail.querySelector('.money');
      const coins = parseCoins(elAmt ? elAmt.textContent : '0');
      const stText = elSt ? elSt.textContent.trim() : 'Hãy thử lại nhé!';
      recordReward(coins, stText, 'lose');
      return true;
    }

    // Fallback nếu web chỉ chèn trực tiếp .reward-card
    const card = document.querySelector('.reward-card');
    if (card && isModalVisible(card)) {
      const elAmt = card.querySelector('.amount');
      const elSt = card.querySelector('.money');
      const coins = parseCoins(elAmt ? elAmt.textContent : '0');
      const stText = elSt ? elSt.textContent.trim() : '';
      recordReward(coins, stText, card.classList.contains('lose') ? 'lose' : 'win');
      return true;
    }

    return false;
  }

  function watchRewardModals() {
    if (!document.body) return;
    checkRewardModal();
    if (typeof MutationObserver !== 'function') return;
    const obs = new MutationObserver(function () {
      if (!S.rewardCaptured) checkRewardModal();
    });
    obs.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['style', 'class']
    });
  }

  function resetCoins() {
    S.lastCoins = 0;
    S.totalCoins = 0;
    S.lastRewardStatus = '';
    lsSet(KEY_LAST_COINS, '0');
    lsSet(KEY_TOTAL_COINS, '0');
    lsSet(KEY_LAST_STATUS, '');
    log('Đã reset xu & tổng xu về 0');
    paint();
  }

  /* ------------------------------------------------------------------ 4. panel UI lớn */
  let elStatus, elRemain, elLog, btnArm, elSrvInput, elDInput;
  let elLastCoins, elTotalCoins, elRewardNote;
  let panelMinimized = false;

  function loadMiniPos() {
    try {
      const raw = lsGet(KEY_MINI_POS, '');
      if (!raw) return { left: 14, top: 14 };
      const j = JSON.parse(raw);
      if (Number.isFinite(j.left) && Number.isFinite(j.top)) return j;
    } catch (e) { }
    return { left: 14, top: 14 };
  }

  function saveMiniPos(left, top) {
    lsSet(KEY_MINI_POS, JSON.stringify({ left: Math.round(left), top: Math.round(top) }));
  }

  function buildPanel() {
    if (document.getElementById('t4-panel')) return;

    const p = document.createElement('div');
    p.id = 't4-panel';
    p.style.cssText = [
      'position:fixed', 'left:50%', 'top:50%', 'transform:translate(-50%,-50%)',
      'z-index:2147483647', 'width:min(540px, 94vw)', 'max-height:94vh', 'overflow:auto',
      'background:rgba(10,16,28,.97)', 'color:#e2e8f0', 'padding:18px 20px',
      'border-radius:18px', 'font:14px/1.45 ui-monospace,Consolas,monospace',
      'box-shadow:0 20px 60px rgba(0,0,0,.75)', 'border:1px solid #264875',
      'backdrop-filter:blur(10px)'
    ].join(';');

    const inputStyle = 'flex:1;min-width:0;padding:9px 11px;border-radius:8px;border:1px solid #334155;background:#0f172a;font-weight:700;font-size:13.5px;outline:none';
    const saveBtnStyle = 'padding:9px 14px;border:0;border-radius:8px;background:#1e3a5f;color:#e0f2fe;font-weight:700;cursor:pointer;font-size:13px';

    p.innerHTML =
      '<div id="t4-header" style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px;user-select:none">' +
      '  <div>' +
      '    <div style="color:#38bdf8;font-weight:900;font-size:18px">⚡ T4 Sniper v4.0</div>' +
      '    <div id="t4-status" style="color:#94a3b8;font-size:12.5px;margin-top:2px">đang khởi động…</div>' +
      '  </div>' +
      '  <button id="t4-toggle" style="padding:6px 11px;border:1px solid #334155;border-radius:8px;background:#1e293b;color:#cbd5e1;font-weight:700;cursor:pointer;font-size:12px">Ẩn gọn</button>' +
      '</div>' +

      '<div id="t4-body">' +
      '  <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:12px">' +
      '    <div style="background:#0f172a;border:1px solid #1e3a5f;border-radius:12px;padding:12px;text-align:center">' +
      '      <div style="color:#94a3b8;font-size:12px">XU PHIÊN NÀY</div>' +
      '      <div id="t4-last-coins" style="color:#4ade80;font-size:28px;font-weight:900;margin-top:2px">0 XU</div>' +
      '    </div>' +
      '    <div style="background:#0f172a;border:1px solid #78350f;border-radius:12px;padding:12px;text-align:center">' +
      '      <div style="color:#fbbf24;font-size:12px">TỔNG XU</div>' +
      '      <div id="t4-total-coins" style="color:#fbbf24;font-size:28px;font-weight:900;margin-top:2px">0 XU</div>' +
      '    </div>' +
      '  </div>' +

      '  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:14px">' +
      '    <div id="t4-reward-note" style="color:#cbd5e1;font-size:12.5px;min-height:18px">—</div>' +
      '    <button id="t4-reset-coins" style="padding:6px 12px;border:1px solid #7f1d1d;border-radius:7px;background:rgba(239,68,68,.16);color:#fca5a5;font-weight:700;cursor:pointer;font-size:12px">Reset xu</button>' +
      '  </div>' +

      '  <div style="background:#0f172a;border:1px solid #1e293b;border-radius:12px;padding:10px 14px;display:flex;justify-content:space-between;align-items:center;margin-bottom:14px">' +
      '    <span style="color:#94a3b8;font-size:14px">Thời gian còn lại:</span>' +
      '    <b id="t4-remain" style="color:#4ade80;font-size:32px;font-variant-numeric:tabular-nums">—</b>' +
      '  </div>' +

      '  <div style="display:flex;align-items:center;gap:7px;margin-bottom:8px">' +
      '    <span style="color:#94a3b8;width:46px;font-weight:700">srv:</span>' +
      '    <input id="t4-srv-input" placeholder="Chưa cấu hình (vd 192.168.1.111:8080)" style="' + inputStyle + ';color:#38bdf8">' +
      '    <button id="t4-srv-save" style="' + saveBtnStyle + '">Lưu</button>' +
      '  </div>' +

      '  <div style="display:flex;align-items:center;gap:7px;margin-bottom:12px">' +
      '    <span style="color:#94a3b8;width:46px;font-weight:700">d:</span>' +
      '    <input id="t4-d-input" placeholder="Để trống nếu không ép d=" style="' + inputStyle + ';color:#a78bfa">' +
      '    <button id="t4-d-save" style="' + saveBtnStyle + '">Lưu</button>' +
      '  </div>' +

      '  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px">' +
      '    <span style="color:#94a3b8;font-weight:700">lead (bắn sớm +ms):</span>' +
      '    <div style="display:flex;align-items:center;gap:5px">' +
      '      <button id="t4-lead-minus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">-</button>' +
      '      <input id="t4-lead-input" type="number" step="10" style="width:82px;padding:6px 8px;text-align:center;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#38bdf8;font-weight:700;font-size:14px">' +
      '      <button id="t4-lead-plus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">+</button>' +
      '    </div>' +
      '  </div>' +

      '  <button id="t4-open" style="width:100%;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,#0ea5e9,#0284c7);color:#fff;font-weight:900;font-size:15px;cursor:pointer">📺 Mở Live</button>' +

      '  <div style="display:flex;gap:8px;margin-top:8px">' +
      '    <button id="t4-arm" style="flex:1;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,#22c55e,#15803d);color:#fff;font-weight:900;font-size:15px;cursor:pointer">ARM</button>' +
      '    <button id="t4-cancel" style="flex:0 0 110px;padding:12px;border:0;border-radius:10px;background:#475569;color:#fff;font-weight:800;font-size:15px;cursor:pointer">Huỷ</button>' +
      '  </div>' +

      '  <div id="t4-log" style="margin-top:12px;padding:8px 10px;background:#070c17;border:1px solid #1e293b;border-radius:8px;color:#94a3b8;white-space:pre-wrap;font-size:11.5px;max-height:110px;overflow:auto"></div>' +
      '</div>';

    (document.body || document.documentElement).appendChild(p);

    const elHeader = document.getElementById('t4-header');
    elStatus = document.getElementById('t4-status');
    elSrvInput = document.getElementById('t4-srv-input');
    elDInput = document.getElementById('t4-d-input');
    elRemain = document.getElementById('t4-remain');
    elLog = document.getElementById('t4-log');
    btnArm = document.getElementById('t4-arm');
    elLastCoins = document.getElementById('t4-last-coins');
    elTotalCoins = document.getElementById('t4-total-coins');
    elRewardNote = document.getElementById('t4-reward-note');

    const elBody = document.getElementById('t4-body');
    const btnToggle = document.getElementById('t4-toggle');

    // Cho phép kéo di chuyển bảng khi đang thu gọn (chuột & cảm ứng)
    let dragging = false;
    let dragOffX = 0, dragOffY = 0;

    function startDrag(clientX, clientY) {
      if (!panelMinimized) return;
      const rect = p.getBoundingClientRect();
      dragging = true;
      dragOffX = clientX - rect.left;
      dragOffY = clientY - rect.top;
      elHeader.style.cursor = 'grabbing';
    }
    function moveDrag(clientX, clientY) {
      if (!dragging || !panelMinimized) return;
      const maxL = Math.max(0, W.innerWidth - p.offsetWidth);
      const maxT = Math.max(0, W.innerHeight - p.offsetHeight);
      const nl = Math.max(0, Math.min(maxL, clientX - dragOffX));
      const nt = Math.max(0, Math.min(maxT, clientY - dragOffY));
      p.style.left = nl + 'px';
      p.style.top = nt + 'px';
    }
    function endDrag() {
      if (!dragging) return;
      dragging = false;
      elHeader.style.cursor = panelMinimized ? 'grab' : 'default';
      const rect = p.getBoundingClientRect();
      saveMiniPos(rect.left, rect.top);
    }

    elHeader.addEventListener('mousedown', function (e) {
      if (e.target === btnToggle) return;
      startDrag(e.clientX, e.clientY);
    });
    W.addEventListener('mousemove', function (e) { moveDrag(e.clientX, e.clientY); });
    W.addEventListener('mouseup', endDrag);

    elHeader.addEventListener('touchstart', function (e) {
      if (e.target === btnToggle || !e.touches[0]) return;
      startDrag(e.touches[0].clientX, e.touches[0].clientY);
    }, { passive: true });
    W.addEventListener('touchmove', function (e) {
      if (!dragging || !e.touches[0]) return;
      moveDrag(e.touches[0].clientX, e.touches[0].clientY);
    }, { passive: true });
    W.addEventListener('touchend', endDrag);

    btnToggle.addEventListener('click', function () {
      panelMinimized = !panelMinimized;
      elBody.style.display = panelMinimized ? 'none' : 'block';
      btnToggle.textContent = panelMinimized ? 'Mở rộng' : 'Ẩn gọn';
      elHeader.style.marginBottom = panelMinimized ? '0' : '14px';
      elHeader.style.cursor = panelMinimized ? 'grab' : 'default';
      if (panelMinimized) {
        const pos = loadMiniPos();
        const maxL = Math.max(0, W.innerWidth - 220);
        const maxT = Math.max(0, W.innerHeight - 60);
        p.style.left = Math.max(0, Math.min(maxL, pos.left)) + 'px';
        p.style.top = Math.max(0, Math.min(maxT, pos.top)) + 'px';
        p.style.transform = 'none';
        p.style.width = 'auto';
        p.style.padding = '10px 14px';
      } else {
        p.style.left = '50%';
        p.style.top = '50%';
        p.style.transform = 'translate(-50%,-50%)';
        p.style.width = 'min(540px, 94vw)';
        p.style.padding = '18px 20px';
      }
    });

    // srv (lấy từ localStorage / GM storage, mặc định rỗng)
    elSrvInput.value = CFG.srvRaw;
    function saveSrv() {
      const raw = elSrvInput.value.trim();
      CFG.srvRaw = raw;
      CFG.srv = normalizeSrv(raw);
      lsSet(KEY_SRV, raw);
      log('srv = ' + (CFG.srv || '(trống)'));
      checkServer();
    }
    document.getElementById('t4-srv-save').addEventListener('click', saveSrv);
    elSrvInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') saveSrv(); });

    // d / forceD (lấy từ localStorage / GM storage, mặc định rỗng)
    elDInput.value = CFG.forcedD;
    function saveD() {
      const raw = elDInput.value.trim();
      CFG.forcedD = raw;
      lsSet(KEY_D, raw);
      log('forceD = ' + (raw || '(trống)'));
    }
    document.getElementById('t4-d-save').addEventListener('click', saveD);
    elDInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') saveD(); });

    document.getElementById('t4-reset-coins').addEventListener('click', resetCoins);

    document.getElementById('t4-open').addEventListener('click', function () {
      const rid = (S.room || '').trim();
      if (!rid) { setStatus('Chưa có room_id!', '#f87171'); return; }
      api('/open?room=' + encodeURIComponent(rid))
        .then(() => { setStatus('Đã mở live!', '#38bdf8'); log('open room ' + rid); })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
    });

    btnArm.addEventListener('click', function () { doArm(true); });

    document.getElementById('t4-cancel').addEventListener('click', function () {
      S.cancelled = true;
      S.armed = false;
      setStatus('đang huỷ…', '#94a3b8');
      paint();
      api('/cancel?session=' + encodeURIComponent(S.session || ''))
        .then(() => {
          S.cancelled = true;
          S.armed = false;
          setStatus('Đã huỷ', '#94a3b8');
          log('cancel ' + (S.session || 'ALL'));
          paint();
        })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
    });

    const elLead = document.getElementById('t4-lead-input');
    function updateLead(val) {
      const n = Math.round(Number(val));
      if (!Number.isFinite(n)) return;
      CFG.leadMs = n;
      elLead.value = n;
      lsSet(KEY_LEAD, n);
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
    if (elLastCoins) elLastCoins.textContent = S.lastCoins.toLocaleString('vi-VN') + ' XU';
    if (elTotalCoins) elTotalCoins.textContent = S.totalCoins.toLocaleString('vi-VN') + ' XU';
    if (elRewardNote) elRewardNote.textContent = S.lastRewardStatus || 'Chưa có kết quả phiên này';
    if (btnArm) {
      btnArm.textContent = S.fired ? 'ĐÃ BẮN' : (S.armed ? 'ĐÃ HẸN' : 'ARM');
      btnArm.style.background = S.fired ? 'linear-gradient(135deg,#64748b,#334155)'
        : (S.armed ? 'linear-gradient(135deg,#f59e0b,#b45309)'
          : 'linear-gradient(135deg,#22c55e,#15803d)');
    }
  }

  /* ------------------------------------------------------------------ 5. arm */
  function doArm(manual) {
    if (!manual && S.cancelled) return;
    if (manual) S.cancelled = false;
    if (S.fired) { setStatus('Phiên này đã bắn rồi', '#facc15'); return; }
    if (!S.endMs) { setStatus('Thiếu ?r=', '#f87171'); return; }
    if (!clockSynced()) { setStatus('Clock chưa sync — đợi 2-3s', '#f87171'); return; }

    const left = remainMs();
    if (left < 0) { setStatus('Đã qua mốc', '#f87171'); return; }

    const forceQ = manual ? '&force=1' : '';
    const inMs = Math.round(left - CFG.leadMs);
    if (inMs <= CFG.minArmMs) {
      api('/tap?room=' + encodeURIComponent(S.room || '') +
        '&session=' + encodeURIComponent(S.session || '') + forceQ)
        .then((j) => {
          if (j && j.ignored) { S.cancelled = true; S.armed = false; setStatus('Đã huỷ', '#94a3b8'); paint(); return; }
          S.fired = true; markFired(); setStatus('Bắn ngay!', '#4ade80'); paint();
        })
        .catch(() => setStatus('Server không trả lời', '#f87171'));
      return;
    }

    setStatus('đang hẹn…', '#38bdf8');
    api('/arm?in_ms=' + inMs +
      '&lead_ms=' + CFG.leadMs +
      '&room=' + encodeURIComponent(S.room || '') +
      '&session=' + encodeURIComponent(S.session) + forceQ)
      .then(function (j) {
        if (!j || !j.ok) { setStatus('Server từ chối', '#f87171'); return; }
        if (j.ignored) {
          S.cancelled = true;
          S.armed = false;
          setStatus('Đã huỷ', '#94a3b8');
          paint();
          return;
        }
        if (S.cancelled) {
          api('/cancel?session=' + encodeURIComponent(S.session || '')).catch(() => { });
          return;
        }
        S.armed = true;
        setStatus('ARMED +' + Math.round(j.in_ms) + 'ms', '#4ade80');
        log('arm ' + Math.round(j.in_ms) + 'ms');
        paint();
      })
      .catch(function () { setStatus('Không tới được server', '#f87171'); });
  }

  function firedKey() { return 't4_fired_' + S.session; }
  function markFired() { lsSet(firedKey(), '1'); }
  function wasFired() { return lsGet(firedKey(), '') === '1'; }

  /* ------------------------------------------------------------------ 6. tick & start */
  let closeScheduled = false;

  function scheduleCloseAfterReward() {
    if (closeScheduled) return;
    closeScheduled = true;
    setStatus('Đã tới mốc — đang chờ lấy xu…', '#4ade80');
    // Chờ 1s sau khi hết giờ rồi chủ động kiểm tra modal (MutationObserver cũng sẽ bắt ngay khi hiện)
    setTimeout(checkRewardModal, 1000);
    setTimeout(checkRewardModal, 2000);
    setTimeout(function () {
      checkRewardModal();
      setStatus('Hoàn tất — tự đóng sau 2s', '#4ade80');
      setTimeout(() => window.close(), 2000);
    }, 3000);
  }

  function tick() {
    if (!S.endMs) return;
    const left = remainMs();
    S.lastRemain = left;
    paint();

    if (!S.fired && left <= 0 && S.armed) {
      S.fired = true; markFired();
      scheduleCloseAfterReward();
    }
    if (!S.rewardCaptured && left <= -1000) {
      checkRewardModal();
    }
    if (CFG.autoArm && !S.armed && !S.fired && !S.cancelled && left > 0 && left <= CFG.autoArmAtMs) {
      doArm(false);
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
    S.rewardCaptured = wasRewarded();

    buildPanel();
    watchRewardModals();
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
