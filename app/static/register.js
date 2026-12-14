// 報名表：依身分顯示學生證欄位、更新右側金額。沒有 JS 時表單仍可正常送出。
(function () {
  var form = document.getElementById('reg-form');
  if (!form) return;
  var fees = JSON.parse(form.dataset.fees);
  var studentBlock = document.getElementById('student-block');

  function val(name) {
    var el = form.querySelector('input[name="' + name + '"]:checked');
    return el ? el.value : '';
  }
  function money(n) { return 'NT$ ' + Number(n).toLocaleString('en-US'); }

  function update() {
    var f = fees[val('identity')];
    studentBlock.hidden = !(f && f.student);
    document.getElementById('s-identity').textContent = f ? f.label : '—';
    document.getElementById('s-price').textContent = f ? money(f.price) : '—';
  }

  form.addEventListener('change', update);
  update();
})();
