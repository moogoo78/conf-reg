// 匯款帳號的「複製」按鈕。
(function () {
  function fallback(text) {   // 非 HTTPS 或舊瀏覽器沒有 navigator.clipboard
    var t = document.createElement('textarea');
    t.value = text;
    t.style.position = 'fixed';
    t.style.opacity = '0';
    document.body.appendChild(t);
    t.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { /* 顯示失敗訊息 */ }
    t.remove();
    return ok ? Promise.resolve() : Promise.reject();
  }
  document.querySelectorAll('.copy-btn').forEach(function (btn) {
    var timer;
    btn.hidden = false;
    btn.setAttribute('aria-live', 'polite');
    btn.addEventListener('click', function () {
      var text = btn.dataset.copy;
      var done = navigator.clipboard ? navigator.clipboard.writeText(text).catch(function () { return fallback(text); }) : fallback(text);
      done.then(function () { btn.textContent = '已複製'; }, function () { btn.textContent = '請手動複製'; })
        .then(function () {
          clearTimeout(timer);
          timer = setTimeout(function () { btn.textContent = '複製'; }, 2000);
        });
    });
  });
})();
