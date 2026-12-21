// ==UserScript==
// @name         T4 Sniper v4.3 - Full (Force D + Mở Live + ARM + Winners Xu)
// @namespace    local.t4sniper
// @version      4.3.0
// @description  Ép d= trên /verify, bắt thụ động response /winners (không tự gửi request), đọc nhiều dạng JSON, UI lớn phủ màn hình & kéo khi thu gọn.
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
  const KEY_WIN_DELAY = 't4_win_delay_ms';
  const KEY_ID_LIST = 't4_id_list';
  const KEY_ID_STATS = 't4_id_stats';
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

  function normalizeId(raw) {
    return String(raw || '').trim().replace(/^@+/, '').toLowerCase();
  }

  function parseIdSet(rawText) {
    const set = new Set();
    String(rawText || '').split(/\r?\n/).forEach(function (line) {
      const id = normalizeId(line);
      if (id) set.add(id);
    });
    return set;
  }

  const CFG = {
    srvRaw: String(lsGet(KEY_SRV, '') || '').trim(),
    srv: normalizeSrv(lsGet(KEY_SRV, '')),
    forcedD: String(lsGet(KEY_D, '') || '').trim(),
    idListRaw: String(lsGet(KEY_ID_LIST, '') || ''),
    leadMs: (function () {
      const raw = lsGet(KEY_LEAD, '');
      if (raw === '') return 1000;
      const v = Number(raw);
      return Number.isFinite(v) ? v : 1000;
    })(),
    winDelayMs: (function () {
      const raw = lsGet(KEY_WIN_DELAY, '');
      if (raw === '') return 1500;
      const v = Number(raw);
      return (Number.isFinite(v) && v >= 0) ? Math.min(15000, Math.round(v)) : 1500;
    })(),
    minArmMs: 150,
    tickMs: 100,
    autoArm: true,
    autoArmAtMs: 6000
  };

  let ID_SET = parseIdSet(CFG.idListRaw);

  function loadIdStats() {
    try {
      const raw = lsGet(KEY_ID_STATS, '');
      if (!raw) return {};
      const j = JSON.parse(raw);
      return (j && typeof j === 'object') ? j : {};
    } catch (e) { return {}; }
  }
  function saveIdStats() {
    try { lsSet(KEY_ID_STATS, JSON.stringify(ID_STATS)); } catch (e) { }
  }
  let ID_STATS = loadIdStats();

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
    lastRaw: '',
    lastWinUrl: '',
    rewardBest: null,
    logLines: []
  };

  /* ------------------------------------------------------------------ 1. tính xu từ response /box/winners */
  function rewardedKey() { return 't4_rewarded_' + S.session; }
  function wasRewarded() { return S.session ? lsGet(rewardedKey(), '') === '1' : false; }
  function markRewarded() { if (S.session) lsSet(rewardedKey(), '1'); }

  /* ---- đọc & hiểu nhiều dạng payload /box/winners ---- */
  function applyPerId(map) {
    Object.keys(map).forEach(function (k) {
      const d = Math.round(Number(map[k]) || 0);
      if (!d) return;
      const cur = ID_STATS[k] || { coins: 0, wins: 0 };
      cur.coins = Math.max(0, Math.round((Number(cur.coins) || 0) + d));
      if (d > 0) cur.wins = (Number(cur.wins) || 0) + 1;
      ID_STATS[k] = cur;
    });
  }

  function boxTag(urlStr) {
    try {
      const u = new URL(String(urlStr || ''), W.location.href);
      const keys = ['box', 'box_id', 'boxid', 'b', 'type', 'type_id', 'kind', 'id', 'r'];
      for (let i = 0; i < keys.length; i++) {
        const v = u.searchParams.get(keys[i]);
        if (v) return keys[i] + '=' + v;
      }
      const last = u.pathname.split('/').filter(Boolean).pop();
      if (last && /^\d+$/.test(last)) return 'path=' + last;
    } catch (e) { }
    return '';
  }

  function unwrapList(data) {
    if (Array.isArray(data)) return data;
    if (!data || typeof data !== 'object') return null;
    const keys = ['data', 'winners', 'list', 'rows', 'result', 'items', 'users', 'records', 'top', 'ranking', 'leaderboard', 'topUsers', 'top_users'];
    for (let i = 0; i < keys.length; i++) {
      const v = data[keys[i]];
      if (v == null) continue;
      const inner = unwrapList(v);
      if (inner) return inner;
    }
    const ks = Object.keys(data);
    if (ks.length && ks.every(function (k) { return typeof data[k] === 'number'; })) {
      return ks.map(function (k) { return k + '/' + k + '/' + data[k]; });
    }
    return null;
  }

  function pickNum(obj, keys) {
    for (let i = 0; i < keys.length; i++) {
      const v = obj[keys[i]];
      if (v === undefined || v === null || v === '') continue;
      const n = Number(String(v).replace(/[^\d.-]/g, ''));
      if (Number.isFinite(n)) return n;
    }
    return NaN;
  }

  function pickStr(obj, keys) {
    for (let i = 0; i < keys.length; i++) {
      const v = obj[keys[i]];
      if (typeof v === 'string' && v.trim()) return v;
      if (typeof v === 'number') return String(v);
    }
    return '';
  }

  const COIN_KEYS = ['coins', 'coin', 'xu', 'amount', 'value', 'reward', 'win', 'total', 'score', 'point', 'points', 'price'];
  const UID_KEYS = ['uid', 'user_id', 'userId', 'userid', 'userUid', 'user_uid'];
  const ID_KEYS = ['id', 'uniqueId', 'unique_id', 'username', 'user_name', 'userName', 'name', 'nickname', 'nick', 'tiktok_id', 'account', 'acc', 'display_id'];

  function entryToRow(entry) {
    if (typeof entry === 'string') {
      const parts = entry.split(/[\/|,;\t]+/).map(function (x) { return String(x).trim(); }).filter(function (x) { return x !== ''; });
      if (parts.length >= 3) return { uid: normalizeId(parts[0]), entryId: normalizeId(parts[1]), coins: parseCoins(parts[2]) };
      if (parts.length === 2) return { uid: '', entryId: normalizeId(parts[0]), coins: parseCoins(parts[1]) };
      return null;
    }
    if (Array.isArray(entry)) {
      if (entry.length >= 3) return { uid: normalizeId(entry[0]), entryId: normalizeId(entry[1]), coins: parseCoins(entry[2]) };
      if (entry.length === 2) return { uid: '', entryId: normalizeId(entry[0]), coins: parseCoins(entry[1]) };
      return null;
    }
    if (entry && typeof entry === 'object') {
      const nested = (entry.user && typeof entry.user === 'object') ? entry.user : null;
      let coins = pickNum(entry, COIN_KEYS);
      if (!Number.isFinite(coins) && nested) coins = pickNum(nested, COIN_KEYS);
      let entryId = pickStr(entry, ID_KEYS);
      let uid = pickStr(entry, UID_KEYS);
      if (nested) {
        if (!entryId) entryId = pickStr(nested, ID_KEYS);
        if (!uid) uid = pickStr(nested, UID_KEYS);
        if (!uid) uid = pickStr(nested, ['id']);
      }
      if (!entryId && !uid) return null;
      return { uid: normalizeId(uid), entryId: normalizeId(entryId), coins: Number.isFinite(coins) ? coins : 0 };
    }
    return null;
  }

  function handleWinnersResponse(data, urlStr, via) {
    const tag = boxTag(urlStr);
    try { S.lastRaw = String(JSON.stringify(data)); } catch (e) { S.lastRaw = String(data); }
    try {
      console.log('[T4][WINNERS] via=' + (via || '?') + ' ' + (tag || '') + ' url=' + (urlStr || '?'));
      console.log('[T4][WINNERS] raw data =', data);
      console.log('[T4][WINNERS] ID_SET =', Array.from(ID_SET));
    } catch (e) { }

    const list = unwrapList(data);
    if (!list) {
      log('WINNERS: dữ liệu không phải list (' + (typeof data) + ') — raw: ' + S.lastRaw.slice(0, 80));
      return false;
    }

    const len = list.length;
    log('WINNERS[' + (via || '?') + ']' + (tag ? ' ' + tag : '') + ' len=' + len);

    if (len === 0) {
      if (!S.rewardCaptured) {
        S.lastCoins = 0;
        lsSet(KEY_LAST_COINS, '0');
        S.lastRewardStatus = 'WINNERS rỗng (0 người trúng)' + (tag ? ' • ' + tag : '');
        lsSet(KEY_LAST_STATUS, S.lastRewardStatus);
        paint();
      }
      log('WINNERS rỗng' + (tag ? ' ' + tag : '') + ' (chỉ đọc từ web, không tự gọi lại)');
      return false;
    }

    let sessionCoins = 0;
    let matchedCount = 0;
    let validRows = 0;
    const hasFilter = ID_SET.size > 0;
    const perId = {};

    list.forEach(function (entry) {
      const row = entryToRow(entry);
      if (!row) return;
      if ((!row.entryId && !row.uid) || !Number.isFinite(row.coins) || row.coins <= 0) return;
      validRows++;
      if (!hasFilter) return;
      const matchedKey = ID_SET.has(row.entryId) ? row.entryId : (ID_SET.has(row.uid) ? row.uid : '');
      if (matchedKey) {
        perId[matchedKey] = (perId[matchedKey] || 0) + row.coins;
        sessionCoins += row.coins;
        matchedCount++;
      }
    });

    if (validRows === 0) {
      log('WINNERS: ' + len + ' phần tử nhưng không đọc được dòng nào — raw: ' + S.lastRaw.slice(0, 120));
      if (!S.rewardCaptured) {
        S.lastRewardStatus = 'WINNERS ' + len + ' dòng lạ' + (tag ? ' (' + tag + ')' : '') + ' — xem Raw';
        lsSet(KEY_LAST_STATUS, S.lastRewardStatus);
        paint();
      }
      return false;
    }

    if (!hasFilter) {
      S.lastRewardStatus = 'Đã bắt /box/winners (' + validRows + ' dòng) nhưng chưa nhập danh sách ID';
      log('Đã bắt /box/winners (' + validRows + ' dòng hợp lệ) — chưa nhập ID!');
      paint();
      return true;
    }

    if (wasRewarded() && !S.rewardCaptured) {
      S.rewardCaptured = true;
      log('WINNERS: bỏ qua (phiên này đã cộng xu rồi)');
      return true;
    }

    sessionCoins = Math.round(sessionCoins);
    const note = matchedCount + ' lượt trúng • ' + ID_SET.size + ' acc (+' + sessionCoins + ' XU)' + (tag ? ' • ' + tag : '');

    if (!S.rewardCaptured) {
      applyPerId(perId);
      S.rewardCaptured = true;
      S.rewardBest = { rows: validRows, coins: sessionCoins, perId: perId, tag: tag };
      S.lastCoins = sessionCoins;
      S.totalCoins = Math.max(0, S.totalCoins + sessionCoins);
      S.lastRewardStatus = note;

      lsSet(KEY_LAST_COINS, S.lastCoins);
      lsSet(KEY_TOTAL_COINS, S.totalCoins);
      lsSet(KEY_LAST_STATUS, S.lastRewardStatus);
      saveIdStats();
      markRewarded();

      log('WINNERS: ' + S.lastRewardStatus + ' | TỔNG: ' + S.totalCoins + ' XU');
      if (elIdModal && elIdModal.style.display === 'flex' && typeof renderIdChipsFn === 'function') renderIdChipsFn();
      paint();
      return true;
    }

    /* đã cộng rồi, nhưng nếu web gọi lại trả về bản đầy đủ hơn -> bù phần chênh */
    const best = S.rewardBest || { rows: 0, coins: 0, perId: {}, tag: '' };
    if (tag && best.tag && tag !== best.tag) {
      log('WINNERS: response của ' + tag + ' nhưng phiên đã cộng cho ' + best.tag + ' → bỏ');
      return true;
    }
    if (validRows > (best.rows || 0)) {
      const diff = {};
      Object.keys(perId).forEach(function (k) {
        const d = perId[k] - (best.perId[k] || 0);
        if (d) diff[k] = d;
      });
      Object.keys(best.perId || {}).forEach(function (k) { if (!(k in perId)) diff[k] = -(best.perId[k] || 0); });
      applyPerId(diff);

      const delta = sessionCoins - (best.coins || 0);
      S.rewardBest = { rows: validRows, coins: sessionCoins, perId: perId, tag: tag || best.tag || '' };
      S.lastCoins = sessionCoins;
      S.totalCoins = Math.max(0, S.totalCoins + delta);
      S.lastRewardStatus = note;

      lsSet(KEY_LAST_COINS, S.lastCoins);
      lsSet(KEY_TOTAL_COINS, S.totalCoins);
      lsSet(KEY_LAST_STATUS, S.lastRewardStatus);
      saveIdStats();

      log('WINNERS: bản đầy đủ hơn (' + validRows + ' dòng) → bù ' + (delta >= 0 ? '+' : '') + delta + ' xu');
      if (elIdModal && elIdModal.style.display === 'flex' && typeof renderIdChipsFn === 'function') renderIdChipsFn();
      paint();
      return true;
    }

    log('WINNERS: bản này không mới hơn (đã có ' + (best.rows || 0) + ' dòng) → bỏ');
    return true;
  }

  function resetCoins() {
    S.lastCoins = 0;
    S.totalCoins = 0;
    S.lastRewardStatus = '';
    ID_STATS = {};
    lsSet(KEY_LAST_COINS, '0');
    lsSet(KEY_TOTAL_COINS, '0');
    lsSet(KEY_LAST_STATUS, '');
    saveIdStats();
    log('Đã reset xu, tổng xu & thống kê từng acc về 0');
    if (elIdModal && elIdModal.style.display === 'flex' && typeof renderIdChipsFn === 'function') {
      renderIdChipsFn();
    }
    paint();
    return true;
  }

  /* ------------------------------------------------------------------ 2. hook fetch & XHR trong page-world (tương thích 100% Firefox Android + Chrome) */
  function syncForcedDToPage() {
    try {
      W.postMessage({ __t4Cmd: 'setD', d: CFG.forcedD || '' }, '*');
      W.postMessage({ __t4Cmd: 'setWinDelay', ms: CFG.winDelayMs || 0 }, '*');
    } catch (e) { }
  }

  window.addEventListener('message', function (ev) {
    const msg = ev && ev.data;
    if (!msg || typeof msg !== 'object' || !msg.__t4Evt) return;
    if (msg.__t4Evt === 'ready') {
      syncForcedDToPage();
      return;
    }
    if (msg.__t4Evt === 'winners_delay') {
      log('Giữ /winners lại ' + (msg.ms || 0) + 'ms rồi mới gửi lên server…');
      return;
    }
    if (msg.__t4Evt === 'verify') {
      try {
        const d = JSON.parse(msg.raw);
        if (d && d.room_id) setRoom(d.room_id);
      } catch (e) { }
      return;
    }
    if (msg.__t4Evt === 'winners') {
      S.lastWinUrl = String(msg.url || S.lastWinUrl || '');
      try {
        const d = JSON.parse(msg.raw);
        handleWinnersResponse(d, msg.url || '', msg.via || 'page');
      } catch (e) {
        log('WINNERS[HTTP ' + (msg.status || '?') + '] lỗi JSON: ' + e.message + ' | ' + String(msg.raw || '').slice(0, 80));
      }
      return;
    }
    if (msg.__t4Evt === 'winners_err') {
      log('WINNERS lỗi: ' + (msg.err || '?'));
      return;
    }
  });

  function injectPageHook() {
    try {
      const code = '(function(){' +
        'if(window.__T4_PAGE_HOOK__)return;window.__T4_PAGE_HOOK__=true;' +
        'var forcedD=' + JSON.stringify(CFG.forcedD || '') + ';' +
        'var winDelayMs=' + Number(CFG.winDelayMs || 0) + ';' +
        String.raw`
window.addEventListener("message",function(e){
  var m=e&&e.data;if(!m)return;
  if(m.__t4Cmd==="setD")forcedD=String(m.d||"").trim();
  if(m.__t4Cmd==="setWinDelay"){var v=Number(m.ms);winDelayMs=(isFinite(v)&&v>=0)?Math.min(15000,Math.round(v)):0;}
});
function isWinUrl(u){return /\/(?:[\w-]+\/)*winners(?:[\/?#]|$)/i.test(String(u||""));}
var origFetch=window.fetch;
if(typeof origFetch==="function"){
window.fetch=function(input,init){
  var urlStr=(input&&input.url)?input.url:String(input||"");
  var isVerify=urlStr.indexOf("/verify")!==-1;
  var isWinners=isWinUrl(urlStr);
  if(isVerify&&forcedD){
    try{var u=new URL(urlStr,location.origin);u.searchParams.set("d",forcedD);var nu=u.toString();input=(input&&input.url)?new Request(nu,input):nu;urlStr=nu;}catch(e){}
  }
  function attachTap(p, viaLabel){
    if(!(isVerify||isWinners)||!p||typeof p.then!=="function")return p;
    return p.then(function(r){
      try{
        if(r){
          var cl=r.clone();
          cl.text().then(function(txt){
            if(isVerify&&r.ok)window.postMessage({__t4Evt:"verify",raw:txt,url:urlStr,via:"fetch"},"*");
            if(isWinners)window.postMessage({__t4Evt:"winners",raw:txt,url:urlStr,status:r.status,via:viaLabel},"*");
          }).catch(function(err){if(isWinners)window.postMessage({__t4Evt:"winners_err",err:String(err)},"*");});
        }
      }catch(err2){if(isWinners)window.postMessage({__t4Evt:"winners_err",err:String(err2)},"*");}
      return r;
    });
  }
  if(isWinners&&winDelayMs>0){
    var self=this, delay=winDelayMs;
    window.postMessage({__t4Evt:"winners_delay",ms:delay,url:urlStr},"*");
    return new Promise(function(resolve,reject){
      setTimeout(function(){
        try{
          attachTap(origFetch.call(self,input,init),"fetch+"+delay+"ms").then(resolve,reject);
        }catch(err){reject(err);}
      },delay);
    });
  }
  return attachTap(origFetch.call(this,input,init),"fetch");
};
}
var OrigXHR=window.XMLHttpRequest;
if(OrigXHR&&OrigXHR.prototype){
  var oo=OrigXHR.prototype.open,os=OrigXHR.prototype.send;
  OrigXHR.prototype.open=function(m,u){this.__t4u=String(u||"");return oo.apply(this,arguments);};
  OrigXHR.prototype.send=function(){
    var xhr=this,u=xhr.__t4u||"",iv=u.indexOf("/verify")!==-1,iw=isWinUrl(u);
    if(iv||iw){
      xhr.addEventListener("load",function(){
        try{
          if(iv&&xhr.status>=200&&xhr.status<300)window.postMessage({__t4Evt:"verify",raw:xhr.responseText,url:u,via:"xhr"},"*");
          if(iw)window.postMessage({__t4Evt:"winners",raw:xhr.responseText,url:u,status:xhr.status,via:"xhr"},"*");
        }catch(e){}
      });
    }
    return os.apply(this,arguments);
  };
}
window.postMessage({__t4Evt:"ready"},"*");
` + '})();';
      const sc = document.createElement('script');
      sc.textContent = code;
      (document.head || document.documentElement).appendChild(sc);
      sc.remove();
      log('Hook page-world OK');
    } catch (e) {
      log('Hook lỗi: ' + e.message);
    }
  }
  /* ------------------------------------------------------------------ 4. tham chiếu DOM (khai báo var sớm tránh TDZ) */
  var elStatus, elRemain, elLog, btnArm, elSrvInput, elDInput;
  var elLastCoins, elTotalCoins, elRewardNote, btnIds, elIdModal, elIdTextarea;
  var renderIdChipsFn = null;
  var panelMinimized = false;

  injectPageHook();

  function setRoom(id) {
    const v = String(id).trim();
    if (!v || v === S.room) return;
    S.room = v;
    log('room_id = ' + v);
    paint();
  }

  /* ------------------------------------------------------------------ 3. tiện ích */
  function log(s) {
    const line = new Date().toTimeString().slice(0, 8) + ' ' + s;
    S.logLines.push(line);
    if (S.logLines.length > 24) S.logLines.shift();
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

  /* ------------------------------------------------------------------ 4. panel UI lớn + modal nhập ID */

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
      'background:#0a101c', 'color:#e2e8f0', 'padding:18px 20px',
      'border-radius:18px', 'font:14px/1.45 ui-monospace,Consolas,monospace',
      'box-shadow:0 16px 40px rgba(0,0,0,.65)', 'border:1px solid #264875'
    ].join(';');

    const inputStyle = 'flex:1;min-width:0;padding:9px 11px;border-radius:8px;border:1px solid #334155;background:#0f172a;font-weight:700;font-size:13.5px;outline:none';
    const saveBtnStyle = 'padding:9px 14px;border:0;border-radius:8px;background:#1e3a5f;color:#e0f2fe;font-weight:700;cursor:pointer;font-size:13px';

    p.innerHTML =
      '<div id="t4-header" style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px;user-select:none">' +
      '  <div>' +
      '    <div style="color:#38bdf8;font-weight:900;font-size:18px">⚡ T4 Sniper v4.3</div>' +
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

      '  <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:14px;flex-wrap:wrap">' +
      '    <div id="t4-reward-note" style="color:#cbd5e1;font-size:12.5px;min-height:18px;flex:1">—</div>' +
      '    <div style="display:flex;gap:6px">' +
      '      <button id="t4-ids-btn" style="padding:6px 12px;border:1px solid #1e40af;border-radius:7px;background:rgba(59,130,246,.18);color:#93c5fd;font-weight:700;cursor:pointer;font-size:12px">📋 IDs (0)</button>' +
      '      <button id="t4-reset-coins" style="padding:6px 12px;border:1px solid #7f1d1d;border-radius:7px;background:rgba(239,68,68,.16);color:#fca5a5;font-weight:700;cursor:pointer;font-size:12px">Reset xu</button>' +
      '    </div>' +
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

      '  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">' +
      '    <span style="color:#94a3b8;font-weight:700">lead (bắn sớm +ms):</span>' +
      '    <div style="display:flex;align-items:center;gap:5px">' +
      '      <button id="t4-lead-minus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">-</button>' +
      '      <input id="t4-lead-input" type="number" step="10" style="width:82px;padding:6px 8px;text-align:center;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#38bdf8;font-weight:700;font-size:14px">' +
      '      <button id="t4-lead-plus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">+</button>' +
      '    </div>' +
      '  </div>' +

      '  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px">' +
      '    <span style="color:#94a3b8;font-weight:700">trễ /winners (ms):</span>' +
      '    <div style="display:flex;align-items:center;gap:5px">' +
      '      <button id="t4-wdel-minus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">-</button>' +
      '      <input id="t4-wdel-input" type="number" min="0" max="15000" step="100" style="width:82px;padding:6px 8px;text-align:center;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fbbf24;font-weight:700;font-size:14px">' +
      '      <button id="t4-wdel-plus" style="padding:6px 12px;border:0;border-radius:6px;background:#334155;color:#fff;font-weight:800;cursor:pointer">+</button>' +
      '    </div>' +
      '  </div>' +

      '  <button id="t4-open" style="width:100%;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,#0ea5e9,#0284c7);color:#fff;font-weight:900;font-size:15px;cursor:pointer">📺 Mở Live</button>' +

      '  <div style="display:flex;gap:8px;margin-top:8px">' +
      '    <button id="t4-arm" style="flex:1;padding:12px;border:0;border-radius:10px;background:linear-gradient(135deg,#22c55e,#15803d);color:#fff;font-weight:900;font-size:15px;cursor:pointer">ARM</button>' +
      '    <button id="t4-cancel" style="flex:0 0 110px;padding:12px;border:0;border-radius:10px;background:#475569;color:#fff;font-weight:800;font-size:15px;cursor:pointer">Huỷ</button>' +
      '  </div>' +

      '  <div id="t4-log" style="margin-top:12px;padding:8px 10px;background:#070c17;border:1px solid #1e293b;border-radius:8px;color:#94a3b8;white-space:pre-wrap;font-size:11.5px;max-height:170px;overflow:auto"></div>' +

      '  <div style="display:flex;gap:8px;margin-top:8px">' +
      '    <button id="t4-raw-w" style="flex:1;padding:9px;border:1px solid #334155;border-radius:8px;background:#1e293b;color:#cbd5e1;font-weight:700;cursor:pointer;font-size:12px">🧾 Xem Raw /winners cuối</button>' +
      '  </div>' +
      '</div>';

    (document.body || document.documentElement).appendChild(p);

    // Modal nhập danh sách ID (mỗi dòng 1 ID)
    const modal = document.createElement('div');
    modal.id = 't4-id-modal';
    modal.style.cssText = [
      'display:none', 'position:fixed', 'inset:0', 'z-index:2147483647',
      'background:rgba(0,0,0,.72)',
      'align-items:center', 'justify-content:center', 'padding:16px'
    ].join(';');
    modal.innerHTML =
      '<div style="width:min(460px,94vw);max-height:90vh;overflow:auto;background:#0f172a;border:1px solid #264875;border-radius:16px;padding:16px 18px;color:#e2e8f0;font:13.5px/1.45 ui-monospace,Consolas,monospace;box-shadow:0 20px 60px rgba(0,0,0,.8)">' +
      '  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
      '    <b style="color:#38bdf8;font-size:15px">📋 Quản lý ID tính xu</b>' +
      '    <button id="t4-id-close" style="border:0;background:transparent;color:#94a3b8;font-size:18px;cursor:pointer">✕</button>' +
      '  </div>' +
      '  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">' +
      '    <span id="t4-id-count" style="color:#94a3b8;font-size:12px">Đang theo dõi: 0 acc</span>' +
      '    <button id="t4-id-clear" style="padding:4px 9px;border:1px solid #7f1d1d;border-radius:6px;background:rgba(239,68,68,.15);color:#fca5a5;font-size:11.5px;font-weight:700;cursor:pointer">Xóa tất cả</button>' +
      '  </div>' +
      '  <div id="t4-id-chips" style="display:flex;flex-wrap:wrap;gap:6px;max-height:140px;overflow:auto;padding:8px;margin-bottom:10px;border-radius:10px;border:1px solid #1e293b;background:#070c17"></div>' +
      '  <div style="color:#94a3b8;font-size:12px;margin-bottom:6px">Thêm / sửa nhanh (mỗi dòng 1 ID, so với phần thứ 2 trong /box/winners)</div>' +
      '  <textarea id="t4-id-textarea" rows="8" placeholder="nhinconmegi38&#10;cvrrna&#10;basanti_25" style="width:100%;padding:10px;border-radius:10px;border:1px solid #334155;background:#070c17;color:#f8fafc;font:13px/1.5 ui-monospace,Consolas,monospace;resize:vertical;outline:none"></textarea>' +
      '  <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:10px">' +
      '    <button id="t4-id-cancel" style="padding:8px 14px;border:0;border-radius:8px;background:#334155;color:#fff;font-weight:700;cursor:pointer">Đóng</button>' +
      '    <button id="t4-id-save" style="padding:8px 16px;border:0;border-radius:8px;background:#0ea5e9;color:#061222;font-weight:800;cursor:pointer">Lưu danh sách</button>' +
      '  </div>' +
      '</div>';
    (document.body || document.documentElement).appendChild(modal);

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
    btnIds = document.getElementById('t4-ids-btn');
    elIdModal = modal;
    elIdTextarea = document.getElementById('t4-id-textarea');
    const elIdChips = document.getElementById('t4-id-chips');
    const elIdCount = document.getElementById('t4-id-count');

    function persistIdSet(newArr) {
      CFG.idListRaw = newArr.join('\n');
      ID_SET = parseIdSet(CFG.idListRaw);
      lsSet(KEY_ID_LIST, CFG.idListRaw);
      elIdTextarea.value = CFG.idListRaw;
      renderIdChips();
      paint();
    }

    function renderIdChips() {
      const list = Array.from(ID_SET).sort(function (a, b) {
        const ca = (ID_STATS[a] && Number(ID_STATS[a].coins)) || 0;
        const cb = (ID_STATS[b] && Number(ID_STATS[b].coins)) || 0;
        if (cb !== ca) return cb - ca;
        return a.localeCompare(b);
      });
      elIdCount.textContent = 'Đang theo dõi: ' + list.length + ' acc (bấm × để bỏ)';
      elIdChips.innerHTML = '';
      if (list.length === 0) {
        const empty = document.createElement('span');
        empty.style.cssText = 'color:#64748b;font-size:12px';
        empty.textContent = 'Chưa có ID nào — dán vào ô bên dưới rồi bấm Lưu danh sách';
        elIdChips.appendChild(empty);
        return;
      }
      list.forEach(function (id) {
        const st = ID_STATS[id] || { coins: 0, wins: 0 };
        const coins = Math.round(Number(st.coins) || 0);
        const wins = Math.round(Number(st.wins) || 0);

        const row = document.createElement('div');
        row.style.cssText = 'width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;border-radius:8px;background:#111c33;border:1px solid #243656;font-size:12.5px';

        const left = document.createElement('span');
        left.style.cssText = 'color:#e2e8f0;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap';
        left.textContent = id;

        const right = document.createElement('div');
        right.style.cssText = 'display:flex;align-items:center;gap:10px;flex:0 0 auto';

        const stat = document.createElement('span');
        stat.style.cssText = 'font-weight:700;color:' + (coins > 0 ? '#4ade80' : '#64748b');
        stat.textContent = coins.toLocaleString('vi-VN') + ' XU (' + wins + ' lần)';

        const del = document.createElement('button');
        del.type = 'button';
        del.textContent = '×';
        del.title = 'Bỏ acc ' + id;
        del.style.cssText = 'border:0;background:rgba(239,68,68,.15);color:#f87171;border-radius:6px;font-weight:900;font-size:14px;line-height:1;cursor:pointer;padding:2px 7px';
        del.addEventListener('click', function () {
          const next = Array.from(ID_SET).filter(x => x !== id);
          persistIdSet(next);
          log('Đã bỏ ID: ' + id);
        });

        right.appendChild(stat);
        right.appendChild(del);
        row.appendChild(left);
        row.appendChild(right);
        elIdChips.appendChild(row);
      });
    }
    renderIdChipsFn = renderIdChips;

    // Mở/đóng/lưu modal ID
    function closeIdModal() { elIdModal.style.display = 'none'; }
    btnIds.addEventListener('click', function () {
      elIdTextarea.value = CFG.idListRaw;
      renderIdChips();
      elIdModal.style.display = 'flex';
      setTimeout(() => elIdTextarea.focus(), 30);
    });
    document.getElementById('t4-id-clear').addEventListener('click', function () {
      if (ID_SET.size === 0) return;
      if (!confirm('Xóa toàn bộ ' + ID_SET.size + ' ID khỏi danh sách?')) return;
      persistIdSet([]);
      log('Đã xóa tất cả ID');
    });
    document.getElementById('t4-id-close').addEventListener('click', closeIdModal);
    document.getElementById('t4-id-cancel').addEventListener('click', closeIdModal);
    elIdModal.addEventListener('click', function (e) {
      if (e.target === elIdModal) closeIdModal();
    });
    document.getElementById('t4-id-save').addEventListener('click', function () {
      const next = Array.from(parseIdSet(elIdTextarea.value));
      persistIdSet(next);
      log('Đã lưu ' + ID_SET.size + ' ID để tính xu');
      closeIdModal();
    });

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
      p.style.left = Math.max(0, Math.min(maxL, clientX - dragOffX)) + 'px';
      p.style.top = Math.max(0, Math.min(maxT, clientY - dragOffY)) + 'px';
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
      syncForcedDToPage();
      log('forceD = ' + (raw || '(trống)'));
    }
    document.getElementById('t4-d-save').addEventListener('click', saveD);
    elDInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') saveD(); });

    document.getElementById('t4-reset-coins').addEventListener('click', resetCoins);

    document.getElementById('t4-raw-w').addEventListener('click', function () {
      const box = document.createElement('div');
      box.style.cssText = 'position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,.8);display:flex;align-items:center;justify-content:center;padding:14px';
      const wrap = document.createElement('div');
      wrap.style.cssText = 'width:min(520px,96vw);max-height:86vh;background:#0f172a;border:1px solid #264875;border-radius:14px;padding:14px;color:#e2e8f0;font:12.5px/1.45 ui-monospace,monospace';
      wrap.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><b style="color:#38bdf8">Raw /winners cuối</b><button id="t4-raw-x" style="border:0;background:transparent;color:#94a3b8;font-size:18px;cursor:pointer">✕</button></div>';
      const ta = document.createElement('textarea');
      ta.value = (S.lastRaw || '(chưa có)') + '\n\nURL: ' + (S.lastWinUrl || '(chưa có)');
      ta.style.cssText = 'width:100%;height:50vh;padding:10px;border-radius:10px;border:1px solid #334155;background:#070c17;color:#f8fafc;font:12px/1.5 ui-monospace,monospace;resize:vertical';
      ta.readOnly = true;
      wrap.appendChild(ta);
      box.appendChild(wrap);
      document.body.appendChild(box);
      box.addEventListener('click', function (e) { if (e.target === box) box.remove(); });
      wrap.querySelector('#t4-raw-x').addEventListener('click', function () { box.remove(); });
      try { ta.focus(); ta.select(); } catch (e) { }
    });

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

    const elWDel = document.getElementById('t4-wdel-input');
    function updateWinDelay(val) {
      const n = Math.max(0, Math.min(15000, Math.round(Number(val))));
      if (!Number.isFinite(n)) return;
      CFG.winDelayMs = n;
      elWDel.value = n;
      lsSet(KEY_WIN_DELAY, n);
      syncForcedDToPage();
      log('trễ /winners = ' + n + 'ms');
    }
    elWDel.value = CFG.winDelayMs;
    elWDel.addEventListener('change', () => updateWinDelay(elWDel.value));
    document.getElementById('t4-wdel-minus').addEventListener('click', () => updateWinDelay(CFG.winDelayMs - 500));
    document.getElementById('t4-wdel-plus').addEventListener('click', () => updateWinDelay(CFG.winDelayMs + 500));
  }

  function setStatus(t, c) {
    if (!elStatus) return;
    elStatus.textContent = t;
    elStatus.style.color = c || '#94a3b8';
  }

  const _painted = { remain: null, last: null, total: null, note: null, ids: null, arm: null };

  function paint() {
    if (elRemain) {
      const rTxt = (S.lastRemain === null) ? '—' : (S.lastRemain / 1000).toFixed(2) + 's';
      if (rTxt !== _painted.remain) {
        _painted.remain = rTxt;
        elRemain.textContent = rTxt;
      }
    }
    if (elLastCoins && S.lastCoins !== _painted.last) {
      _painted.last = S.lastCoins;
      elLastCoins.textContent = S.lastCoins.toLocaleString('vi-VN') + ' XU';
    }
    if (elTotalCoins && S.totalCoins !== _painted.total) {
      _painted.total = S.totalCoins;
      elTotalCoins.textContent = S.totalCoins.toLocaleString('vi-VN') + ' XU';
    }
    if (elRewardNote) {
      const nTxt = S.lastRewardStatus || 'Chờ response /box/winners…';
      if (nTxt !== _painted.note) {
        _painted.note = nTxt;
        elRewardNote.textContent = nTxt;
      }
    }
    if (btnIds && ID_SET.size !== _painted.ids) {
      _painted.ids = ID_SET.size;
      btnIds.textContent = '📋 IDs (' + ID_SET.size + ')';
    }
    if (btnArm) {
      const armKey = S.fired ? 'fired' : (S.armed ? 'armed' : 'idle');
      if (armKey !== _painted.arm) {
        _painted.arm = armKey;
        btnArm.textContent = S.fired ? 'ĐÃ BẮN' : (S.armed ? 'ĐÃ HẸN' : 'ARM');
        btnArm.style.background = S.fired ? 'linear-gradient(135deg,#64748b,#334155)'
          : (S.armed ? 'linear-gradient(135deg,#f59e0b,#b45309)'
            : 'linear-gradient(135deg,#22c55e,#15803d)');
      }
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
    setStatus('Đã tới mốc — chờ /box/winners…', '#4ade80');
    // setTimeout(function () {
    //   setStatus('Hoàn tất — tự đóng sau 2s', '#4ade80');
    //   setTimeout(() => window.close(), 2000);
    // }, 3500);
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
