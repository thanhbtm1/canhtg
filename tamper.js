// ==UserScript==
// @name         Canh thoi gian
// @namespace    http://tampermonkey.net/
// @version      2026-12-16
// @description  try to take over the world!
// @author       You
// @match        *://i.junb.io.vn/box-countdown/*
// @icon         data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @connect      127.0.0.1
// ==/UserScript==

(function() {
    'use strict';
    const TRIGGER_AT_MS = 1000;
    let triggered = false;

    const rParam = new URLSearchParams(window.location.search).get('r');
    if (!rParam) return;
    const { end_time } = JSON.parse(decodeURIComponent(escape(atob(rParam))));
    const endTimeMs = new Date(end_time).getTime();

    function checkTime() {
        const offset = window._so?.offset || 0;
        const delta = JSON.parse(localStorage.getItem('delta_time') || '0') || 0;
        const remainingMs = endTimeMs - (Date.now() + offset) + delta;

        if (!triggered && remainingMs <= TRIGGER_AT_MS && remainingMs > -500) {
            triggered = true;
            GM_xmlhttpRequest({
                method: "GET",
                url: "http://127.0.0.1:8080/tap",
                onload: () => alert(`⚡ [HOOK] Đã kích hoạt thành công tại ${remainingMs.toFixed(1)}ms!`),
                onerror: (err) => console.error("❌ [HOOK] Lỗi gọi server:", err)
            });
        }
        if (!triggered) requestAnimationFrame(checkTime);
    }

    requestAnimationFrame(checkTime);
    // Your code here...
})();
