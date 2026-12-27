// 報名與會費表單：寄送信箱驗證碼並檢查。是否通過以伺服器的紀錄為準，這裡只負責畫面。
(function () {
  var form = document.getElementById('reg-form');
  var email = document.getElementById('email');
  var send = document.getElementById('email-send');
  var row = document.getElementById('email-code-row');
  var code = document.getElementById('email-code');
  var check = document.getElementById('email-check');
  var status = document.getElementById('email-status');
  if (!form || !send) return;
  var current = email.value.trim();   // 目前畫面狀態所屬的信箱

  function show(text, bad) {
    status.textContent = text;
    status.className = bad ? 'err' : 'note';
  }

  function verified() {
    row.hidden = true;
    send.hidden = true;
    var err = document.getElementById('err-email');
    if (err) err.remove();
    email.removeAttribute('aria-invalid');
    show('✓ 信箱已驗證');
  }

  function call(btn, withCode, done) {
    var address = email.value.trim();
    var data = new FormData();
    data.append('csrf', form.querySelector('input[name=csrf]').value);
    data.append('email', address);
    if (withCode) data.append('code', code.value);
    current = address;
    btn.disabled = true;
    fetch(send.dataset.url, { method: 'POST', body: data, credentials: 'same-origin' })
      .then(function (res) { return res.json(); })
      .then(function (d) {
        if (email.value.trim() !== address) return;   // 等待期間改了信箱
        if (d.error) show(d.error, true);
        else if (d.verified) verified();
        else done();
      })
      .catch(function () { show('暫時無法連線，請稍後再試；仍不行請重新整理頁面。', true); })
      .then(function () { btn.disabled = false; });
  }

  send.addEventListener('click', function () {
    show('寄送中…');
    call(send, false, function () {
      row.hidden = false;
      code.value = '';
      code.focus();
      send.textContent = '重新寄送';
      show('驗證碼已寄出，15 分鐘內有效。沒收到請檢查垃圾郵件匣。');
    });
  });
  check.addEventListener('click', function () {
    if (!code.value.trim()) { show('請填寫信中的 6 位數字。', true); return; }
    call(check, true, function () {});
  });
  code.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); check.click(); }
  });
  email.addEventListener('input', function () {
    if (email.value.trim() === current) return;
    current = null;
    row.hidden = true;
    send.hidden = false;
    send.textContent = '寄送驗證碼';
    show('確認信與查詢碼會寄到這個信箱，請先完成驗證。');
  });
})();
