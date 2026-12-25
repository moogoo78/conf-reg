// 各表單共用：換驗證碼、防止重複送出。
(function () {
  var refresh = document.getElementById('captcha-refresh');
  var img = document.getElementById('captcha-img');
  if (refresh && img) {
    refresh.hidden = false;
    refresh.addEventListener('click', function () {
      img.src = img.src.split('?')[0] + '?t=' + Date.now();
      document.querySelector('input[name=captcha]').value = '';
    });
  }
  // 繳費時間：選單與文字欄互相同步，送出的是文字欄
  var time = document.getElementById('paid_time');
  var pick = document.querySelector('.time-pick');
  if (time && pick) {
    var sel = pick.querySelectorAll('select');
    var sync = function () {
      var m = /^(\d{1,2}):?(\d{2})$/.exec(time.value.trim());
      sel[0].value = m && +m[1] < 24 ? ('0' + m[1]).slice(-2) : '';
      sel[1].value = m && +m[2] < 60 ? m[2] : '';
    };
    pick.hidden = false;
    pick.addEventListener('change', function () {
      if (sel[0].value && !sel[1].value) sel[1].value = '00';
      if (sel[0].value) time.value = sel[0].value + ':' + sel[1].value;
    });
    time.addEventListener('input', sync);
    sync();
  }
  document.querySelectorAll('form.js-form').forEach(function (form) {
    form.addEventListener('submit', function () {
      var btn = form.querySelector('button[type=submit]');
      btn.disabled = true;
      btn.textContent = '送出中…';
    });
  });
})();
