// 報名與摘要表單共用：換驗證碼、防止重複送出。
(function () {
  var form = document.querySelector('form.js-form');
  if (!form) return;
  var refresh = document.getElementById('captcha-refresh');
  var img = document.getElementById('captcha-img');
  if (refresh && img) {
    refresh.hidden = false;
    refresh.addEventListener('click', function () {
      img.src = img.src.split('?')[0] + '?t=' + Date.now();
      form.querySelector('input[name=captcha]').value = '';
    });
  }
  form.addEventListener('submit', function () {
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true;
    btn.textContent = '送出中…';
  });
})();
