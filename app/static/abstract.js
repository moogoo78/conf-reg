// 摘要表單：新增／移除作者、字數計算、斜體標記、即時排版預覽。沒有 JS 時表單仍可送出（預設 3 列作者）。
(function () {
  var form = document.getElementById('abs-form');
  if (!form) return;
  var LIMIT_ZH = +form.dataset.limitZh, LIMIT_EN = +form.dataset.limitEn, MAX = +form.dataset.maxAuthors;
  var TITLE_ZH = +form.dataset.titleLimitZh, TITLE_EN = +form.dataset.titleLimitEn;
  var CJK = /[㐀-鿿豈-﫿]/;
  var list = document.getElementById('authors');
  var addBtn = document.getElementById('add-author');
  var counter = document.getElementById('counter');
  var titleCounter = document.getElementById('title-counter');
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

  // 與伺服器 ITALIC_RE 相同的規則。前一字不能是星號的條件另外檢查：舊版 Safari 不支援 lookbehind
  var NO_LEAD = '\\s,.;:!?、，。；：！？)）\\]」』';
  var ITALIC = new RegExp('\\*(?![' + NO_LEAD + '])(?=[^*\\n]*\\p{L})([^*\\n]*[^*\\s])\\*(?!\\*)', 'gu');

  // 找出所有斜體標記，start／end 含前後的星號
  function spans(text) {
    var out = [], m;
    ITALIC.lastIndex = 0;
    while ((m = ITALIC.exec(text))) {
      if (m.index && text[m.index - 1] === '*') ITALIC.lastIndex = m.index + 1;
      else out.push({ start: m.index, end: m.index + m[0].length, text: m[1] });
    }
    return out;
  }

  function appendItalic(parent, text) {
    var pos = 0;
    spans(text).forEach(function (s) {
      parent.appendChild(document.createTextNode(text.slice(pos, s.start)));
      parent.appendChild(el('i', '', s.text));
      pos = s.end;
    });
    parent.appendChild(document.createTextNode(text.slice(pos)));
    return parent;
  }

  // 每行各自加上星號，前後的空白與標點留在外面；不能標的（沒有字母、本身含星號）維持原樣
  function mark(text) {
    return text.split('\n').map(function (line) {
      var m = new RegExp('^([' + NO_LEAD + ']*)(.*?)([\\s,;:、，。；：]*)$', 'u').exec(line);
      return m && /\p{L}/u.test(m[2]) && m[2].indexOf('*') < 0 ? m[1] + '*' + m[2] + '*' + m[3] : line;
    }).join('\n');
  }

  // 取代欄位中的一段文字。execCommand 才能用 Ctrl+Z 復原，不支援時直接改值
  function replaceRange(field, start, end, text) {
    field.focus();
    field.setSelectionRange(start, end);
    if (!document.execCommand('insertText', false, text)) {
      field.setRangeText(text, start, end, 'end');
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  // 選取範圍設為斜體；已經在斜體內就取消。回傳要顯示的提示
  function toggleItalic(field) {
    var v = field.value, start = field.selectionStart, end = field.selectionEnd;
    while (start < end && /\s/.test(v[start])) start++;
    while (end > start && /\s/.test(v[end - 1])) end--;
    var all = spans(v), i, s;
    for (i = 0; i < all.length; i++) {
      s = all[i];
      if (start === end ? s.start < start && end < s.end : s.start <= start && end <= s.end) {
        replaceRange(field, s.start, s.end, s.text);
        field.setSelectionRange(s.start, s.start + s.text.length);
        return '';
      }
    }
    if (start === end) return '請先選取要設為斜體的文字，再按「斜體」。';
    // 與選取範圍重疊或相連的斜體合併成一段
    all.forEach(function (s) {
      if (s.start <= end && s.end >= start) { start = Math.min(start, s.start); end = Math.max(end, s.end); }
    });
    var old = v.slice(start, end), text = old;
    spans(old).reverse().forEach(function (s) { text = text.slice(0, s.start) + s.text + text.slice(s.end); });
    var marked = mark(text);
    if (marked === text) return '選取的文字沒有字母或含有星號，無法設為斜體。';
    replaceRange(field, start, end, marked);
    field.setSelectionRange(start, start + marked.length);
    return '';
  }

  // 從 Word 等處貼上：以純文字為準，對照 HTML 找出斜體字並加上星號。沒有斜體或對不起來時回傳 null
  function italicPaste(html, text) {
    var chars = [], flags = [];
    (function walk(node, on) {
      if (node.nodeType === 3) {
        node.data.replace(/\s+/g, '').split('').forEach(function (c) { chars.push(c); flags.push(on); });
      } else if (node.nodeType === 1 && !/^(style|script)$/i.test(node.tagName)) {
        var style = node.style && node.style.fontStyle;
        on = style ? /italic|oblique/.test(style) : on || /^(i|em)$/i.test(node.tagName);
        node.childNodes.forEach(function (n) { walk(n, on); });
      }
    })(new DOMParser().parseFromString(html, 'text/html').body, false);
    if (flags.indexOf(true) < 0 || chars.join('') !== text.replace(/\s+/g, '')) return null;

    var out = '', run = '', space = '', k = 0;
    text.split('').forEach(function (c) {
      if (/\s/.test(c)) { space += c; return; }
      if (flags[k++]) {
        run += space + c;     // 斜體字之間的空白也算在內，「Quercus glauca」才會是同一段
        if (run.length === space.length + 1) { out += space; run = c; }
      } else {
        out += mark(run) + space + c;
        run = '';
      }
      space = '';
    });
    out += mark(run) + space;
    return out === text ? null : out;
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

  function showCount(target, text, zhLimit, enLimit) {
    var c = count(text);
    var limit = c.zh ? zhLimit : enLimit;
    target.textContent = c.n ? (c.zh ? '中文 ' + c.n + ' / ' + limit + ' 字' : 'English ' + c.n + ' / ' + limit + ' words') : '';
    target.classList.toggle('over', c.n > limit);
  }

  function render() {
    var title = form.querySelector('input[name=title]').value.trim();
    var text = body.value.trim();
    showCount(counter, body.value, LIMIT_ZH, LIMIT_EN);
    showCount(titleCounter, title, TITLE_ZH, TITLE_EN);

    var list_ = authors();
    preview.textContent = '';
    if (!title && !list_.length && !text) {
      preview.appendChild(el('p', 'note', '填寫標題、作者與內容後，這裡會顯示排版結果。'));
      return;
    }
    var zh = CJK.test(title + text);
    var doc = el('div', 'abs-doc ' + (zh ? 'zh' : 'en'));
    doc.appendChild(appendItalic(el('p', 'abs-title'), title || '（標題）'));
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
    doc.appendChild(appendItalic(el('div', 'abs-body'), text || '（摘要內容）'));
    var kws = Array.prototype.map.call(form.querySelectorAll('input[name=keyword]'), function (i) { return i.value.trim(); }).filter(Boolean);
    if (kws.length) {
      var kw = el('p', 'abs-kw');
      kw.appendChild(el('strong', '', zh ? '關鍵字：' : 'Keywords: '));
      kws.forEach(function (k, i) {
        if (i) kw.appendChild(document.createTextNode(zh ? '、' : ', '));
        appendItalic(kw, k);
      });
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
  function showItalicMsg(field, msg) {
    var p = document.getElementById(field.id + '-msg');
    if (p) { p.textContent = msg; p.hidden = !msg; }
  }
  form.querySelectorAll('.italic-btn').forEach(function (btn) {
    var field = document.getElementById(btn.dataset.for);
    btn.hidden = false;
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });   // 保留欄位的選取範圍
    btn.addEventListener('click', function () { showItalicMsg(field, toggleItalic(field)); });
  });
  form.querySelectorAll('input[name=title], textarea[name=body], input[name=keyword]').forEach(function (field) {
    field.addEventListener('input', function () { showItalicMsg(field, ''); });
    field.addEventListener('keydown', function (e) {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== 'i') return;
      e.preventDefault();
      showItalicMsg(field, toggleItalic(field));
    });
    field.addEventListener('paste', function (e) {
      var html = e.clipboardData && e.clipboardData.getData('text/html');
      if (!html) return;
      var text = e.clipboardData.getData('text/plain').replace(/\r\n?/g, '\n');
      if (field.tagName === 'INPUT') text = text.replace(/\s*\n\s*/g, ' ').trim();
      var marked = italicPaste(html, text);
      if (marked === null) return;   // 照瀏覽器原本的方式貼上
      e.preventDefault();
      replaceRange(field, field.selectionStart, field.selectionEnd, marked);
    });
  });
  form.addEventListener('input', render);
  form.addEventListener('change', render);
  form.addEventListener('submit', renumber);
  renumber();
  render();
})();
