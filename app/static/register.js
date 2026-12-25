// 報名與會費表單：自動查詢會員狀態並限制可選身分、顯示學生證欄位、更新右側明細。
// 沒有 JS 時表單仍可送出，會員狀態由伺服器在送出時檢查。
(function () {
  var form = document.getElementById('reg-form');
  if (!form) return;
  var fees = JSON.parse(form.dataset.fees);
  var studentBlock = document.getElementById('student-block');
  var nameInput = document.getElementById('name');
  var duplicate = document.getElementById('duplicate-note');
  var application = document.getElementById('application-block');
  var result = document.getElementById('member-result');
  var sMember = document.getElementById('s-member');
  var sItems = document.getElementById('s-items');
  var radios = Array.prototype.slice.call(form.querySelectorAll('input[name=identity]'));
  var seq = 0;             // 只採用最後一次查詢的結果
  var lastName = null;     // 已查詢（或查詢中）的姓名

  function money(n) { return 'NT$ ' + Number(n).toLocaleString('en-US'); }

  function update() {
    var picked = radios.filter(function (r) { return r.checked; })[0];
    var f = picked && fees[picked.value];
    studentBlock.hidden = !(f && f.student);
    document.getElementById('s-identity').textContent = f ? f.label : '—';
    document.getElementById('s-price').textContent = f ? money(f.price) : '—';
    sItems.textContent = '';
    (f ? f.items : []).forEach(function (item) {
      var row = document.createElement('div');
      row.className = 'row';
      [item[0], money(item[1])].forEach(function (t) {
        var s = document.createElement('span');
        s.textContent = t;
        row.appendChild(s);
      });
      sItems.appendChild(row);
    });
  }

  function allow(ids) {
    radios.forEach(function (r) {
      r.disabled = !!ids && ids.indexOf(r.value) < 0;
      if (r.disabled) r.checked = false;
    });
    update();
  }

  function reset(message) {
    seq++;
    lastName = null;
    sMember.textContent = '—';
    result.textContent = message;
    duplicate.hidden = true;
    application.hidden = true;
    allow(null);
  }

  function lookup() {
    var name = nameInput.value.trim();
    if (!name) { reset('請先填寫姓名。'); return; }
    if (name === lastName) return;
    reset('查詢中…');
    lastName = name;
    var mine = seq;
    var data = new FormData();
    data.append('csrf', form.querySelector('input[name=csrf]').value);
    data.append('name', name);
    fetch(form.dataset.lookup, { method: 'POST', body: data, credentials: 'same-origin' })
      .then(function (res) { return res.json(); })
      .then(function (d) {
        if (mine !== seq) return;
        if (d.error) { reset(d.error); return; }
        result.textContent = '會員狀態：' + d.status + d.note;
        duplicate.hidden = !d.duplicate;
        application.hidden = !d.needs_application;
        sMember.textContent = d.status;
        allow(d.allowed);
      })
      .catch(function () {
        if (mine === seq) reset('暫時無法查詢，送出報名時會再檢查會員狀態。');
      });
  }

  nameInput.addEventListener('change', lookup);
  nameInput.addEventListener('input', function () {
    if (nameInput.value.trim() !== lastName) reset('姓名填寫完成後，會自動查詢會員狀態。');
  });
  nameInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); lookup(); }
  });
  form.addEventListener('change', update);
  update();
  if (nameInput.value.trim()) lookup();
})();
