// 報名表的即時互動：切換欄位、拖放檔案、更新右側摘要。沒有 JS 時表單仍可正常送出。
(function () {
  var form = document.getElementById('reg-form');
  if (!form) return;
  var fees = JSON.parse(form.dataset.fees);
  var presLabels = { none: '不發表', oral: '口頭發表', poster: '海報發表' };
  var studentBlock = document.getElementById('student-block');
  var abstractBlock = document.getElementById('abstract-block');
  var fileInput = document.getElementById('abstract-file');
  var drop = document.getElementById('drop');
  var fname = document.getElementById('fname');

  function val(name) {
    var el = form.querySelector('input[name="' + name + '"]:checked');
    return el ? el.value : '';
  }
  function money(n) { return 'NT$ ' + Number(n).toLocaleString('en-US'); }

  function update() {
    var f = fees[val('identity')];
    var pres = val('presentation');
    var presenting = pres === 'oral' || pres === 'poster';
    studentBlock.hidden = !(f && f.student);
    abstractBlock.hidden = !presenting;
    abstractBlock.querySelectorAll('input[name=abstract_title], input[name=authors]').forEach(function (el) {
      el.required = presenting;
    });
    var file = fileInput.files && fileInput.files[0];
    fname.textContent = file ? file.name : '拖曳或選擇摘要檔案';
    document.getElementById('s-identity').textContent = f ? f.label : '—';
    document.getElementById('s-price').textContent = f ? money(f.price) : '—';
    document.getElementById('s-pres').textContent = presLabels[pres] || '—';
    document.getElementById('s-file').textContent = presenting ? (file ? file.name : '尚未上傳') : '—';
  }

  form.addEventListener('change', update);
  ['dragenter', 'dragover'].forEach(function (t) {
    drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add('over'); });
  });
  ['dragleave', 'drop'].forEach(function (t) {
    drop.addEventListener(t, function () { drop.classList.remove('over'); });
  });
  drop.addEventListener('drop', function (e) {
    e.preventDefault();
    if (e.dataTransfer.files.length) {
      fileInput.files = e.dataTransfer.files;
      update();
    }
  });
  var refresh = document.getElementById('captcha-refresh');
  var img = document.getElementById('captcha-img');
  refresh.hidden = false;
  refresh.addEventListener('click', function () {
    img.src = img.src.split('?')[0] + '?t=' + Date.now();
    form.querySelector('input[name=captcha]').value = '';
  });
  form.addEventListener('submit', function () {
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true;
    btn.textContent = '送出中…';
  });
  update();
})();
