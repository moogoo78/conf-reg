// 摘要表單：新增／移除作者、字數計算、即時排版預覽。沒有 JS 時表單仍可送出（預設 3 列作者）。
(function () {
  var form = document.getElementById('abs-form');
  if (!form) return;
  var LIMIT_ZH = +form.dataset.limitZh, LIMIT_EN = +form.dataset.limitEn, MAX = +form.dataset.maxAuthors;
  var CJK = /[㐀-鿿豈-﫿]/;
  var list = document.getElementById('authors');
  var addBtn = document.getElementById('add-author');
  var counter = document.getElementById('counter');
  var preview = document.getElementById('preview');
  var body = form.querySelector('textarea[name=body]');

  var FULL = /[\u2014\u2026\u3001-\u30ff\u3100-\u312f\u3400-\u9fff\uf900-\ufaff\ufe30-\ufe4f\uff01-\uff60\uffe0-\uffe6\u{20000}-\u{3ffff}]/gu;

  // 與伺服器 count_abstract 相同的規則：含中文字時計全形字與全形標點，夾雜的英文單字各算 1 字；否則以英文字數計
  function count(text) {
    if (CJK.test(text)) {
      var words = text.replace(FULL, ' ').split(/\s+/).filter(function (w) { return /[\p{L}\p{N}]/u.test(w); });
      return { n: (text.match(FULL) || []).length + words.length, zh: true };
    }
    var t = text.trim();
    return { n: t ? t.split(/\s+/).length : 0, zh: false };
  }

  function rows() { return Array.prototype.slice.call(list.querySelectorAll('.author-row')); }

  function renumber() {
    rows().forEach(function (row, i) {
      row.querySelector('.author-no').textContent = i + 1;
      row.querySelector('input[name=author_attend]').value = i;
      var rm = row.querySelector('.remove-author');
      rm.hidden = rows().length <= 1;
      rm.setAttribute('aria-label', '移除第 ' + (i + 1) + ' 位作者');
    });
    addBtn.hidden = rows().length >= MAX;
  }

  function authors() {
    var out = [];
    rows().forEach(function (row) {
      var name = row.querySelector('input[name=author_name]').value.trim();
      var aff = row.querySelector('input[name=author_aff]').value.trim();
      if (name || aff) out.push({ name: name, aff: aff, attending: row.querySelector('input[name=author_attend]').checked });
    });
    return out;
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function render() {
    var title = form.querySelector('input[name=title]').value.trim();
    var text = body.value.trim();
    var c = count(body.value);
    var limit = c.zh ? LIMIT_ZH : LIMIT_EN;
    counter.textContent = c.n ? (c.zh ? '中文 ' + c.n + ' / ' + limit + ' 字' : 'English ' + c.n + ' / ' + limit + ' words') : '';
    counter.classList.toggle('over', c.n > limit);

    var list_ = authors();
    preview.textContent = '';
    if (!title && !list_.length && !text) {
      preview.appendChild(el('p', 'note', '填寫標題、作者與內容後，這裡會顯示排版結果。'));
      return;
    }
    var zh = CJK.test(title + text);
    var doc = el('div', 'abs-doc ' + (zh ? 'zh' : 'en'));
    doc.appendChild(el('p', 'abs-title', title || '（標題）'));
    var affs = [], line = el('p', 'abs-authors');
    list_.forEach(function (a, i) {
      var nums = a.aff.split(/[;；]/).map(function (x) { return x.trim(); }).filter(Boolean).map(function (x) {
        if (affs.indexOf(x) < 0) affs.push(x);
        return affs.indexOf(x) + 1;
      });
      line.appendChild(el('span', a.attending ? 'attending' : '', a.name || '（姓名）'));
      line.appendChild(el('sup', '', nums.join(',')));
      if (i < list_.length - 1) line.appendChild(document.createTextNode(zh ? '、' : ', '));
    });
    doc.appendChild(line);
    var ul = el('ul', 'abs-affs');
    affs.forEach(function (t, i) { ul.appendChild(el('li', '', (i + 1) + '. ' + t)); });
    doc.appendChild(ul);
    doc.appendChild(el('div', 'abs-body', text || '（摘要內容）'));
    var kws = Array.prototype.map.call(form.querySelectorAll('input[name=keyword]'), function (i) { return i.value.trim(); }).filter(Boolean);
    if (kws.length) {
      var kw = el('p', 'abs-kw');
      kw.appendChild(el('strong', '', zh ? '關鍵字：' : 'Keywords: '));
      kw.appendChild(document.createTextNode(kws.join(zh ? '、' : ', ')));
      doc.appendChild(kw);
    }
    preview.appendChild(doc);
  }

  addBtn.addEventListener('click', function () {
    var last = rows()[rows().length - 1];
    var row = last.cloneNode(true);
    row.querySelectorAll('input[type=text]').forEach(function (i) { i.value = ''; });
    row.querySelector('input[type=checkbox]').checked = false;
    list.appendChild(row);
    renumber();
    row.querySelector('input[name=author_name]').focus();
  });
  list.addEventListener('click', function (e) {
    if (!e.target.classList.contains('remove-author')) return;
    e.target.closest('.author-row').remove();
    renumber();
    render();
  });
  form.addEventListener('input', render);
  form.addEventListener('change', render);
  form.addEventListener('submit', renumber);
  renumber();
  render();
})();
