(() => {
  'use strict';
  const form = document.querySelector('form[data-quarter-hours]');
  if (!form) return;
  const data = document.getElementById('booking-calendar');
  const rules = data && JSON.parse(data.textContent);
  const pad = n => String(n).padStart(2, '0');
  const step = 15;
  const day = 1440;
  // Treat the server's local dates as calendar labels even on a device abroad.
  const epoch = Date.parse((rules?.day || '1970-01-01') + 'T00:00Z');
  const stamp = n => new Date(epoch + n * 60000).toISOString().slice(0, 16);
  const date = n => stamp(n).slice(0, 10);
  const minutes = value => (Date.parse(value + 'Z') - epoch) / 60000;
  const midnight = d => minutes(d + 'T00:00');
  const ceil = n => Math.ceil(n / step) * step;
  const floor = n => Math.floor(n / step) * step;
  const wholeDay = Array.from({length: 96}, (_, i) => i * step);

  function options(select, values, preferred) {
    const unique = [...new Set(values)];
    select.replaceChildren(...unique.map(n => new Option(pad(n), pad(n))));
    if (unique.includes(preferred)) select.value = pad(preferred);
    select.disabled = !unique.length;
  }

  function picker(field, label) {
    const wrapper = document.createElement('span');
    wrapper.className = 'quarter-picker';
    const d = document.createElement('input');
    d.type = 'date';
    d.required = field.required;
    d.value = field.value.slice(0, 10);
    const h = document.createElement('select');
    const m = document.createElement('select');
    const colon = document.createElement('span');
    colon.textContent = ':';
    wrapper.append(d, h, colon, m);
    field.after(wrapper);
    field.type = 'hidden';
    if (field.id) {
      d.id = field.id + '-date';
      const caption = form.querySelector('label[for="' + field.id + '"]');
      if (caption) caption.htmlFor = d.id;
    }
    d.setAttribute('aria-label', label + '日期');
    h.setAttribute('aria-label', label + '小时');
    m.setAttribute('aria-label', label + '分钟');
    function set(slots, preferred) {
      const time = preferred >= 0 ? preferred % day : NaN;
      options(h, slots.map(n => Math.floor(n / 60)), Math.floor(time / 60));
      options(m, slots.filter(n => Math.floor(n / 60) === Number(h.value)).map(n => n % 60), time % 60);
      field.value = d.value && slots.length ? d.value + 'T' + h.value + ':' + m.value : '';
    }
    function value() {
      return d.value && h.value && m.value ? midnight(d.value) + Number(h.value) * 60 + Number(m.value) : NaN;
    }
    const initial = minutes(field.value);
    set(wholeDay, Number.isFinite(initial) ? initial : 9 * 60);
    return {d, h, m, set, value, field, wrapper};
  }

  function simplePair(row) {
    const fields = row.querySelectorAll('input[type=datetime-local]');
    if (fields.length !== 2) return;
    const start = picker(fields[0], '开始');
    const end = picker(fields[1], '结束');
    function update() {
      start.set(wholeDay, start.value());
      const first = start.value() + step;
      end.d.min = Number.isFinite(first) ? date(first) : '';
      if (end.d.value && end.d.value < end.d.min) end.d.value = end.d.min;
      const slots = wholeDay.filter(n => !end.d.value || !Number.isFinite(first) || midnight(end.d.value) + n >= first);
      end.set(slots, end.value() < first ? first : end.value());
    }
    [start, end].forEach(p => p.wrapper.addEventListener('change', update));
    update();
  }

  if (!rules) {
    form.querySelectorAll('[data-period], [data-formset="windows"] .set-row').forEach(simplePair);
    form.addEventListener('formset-added', event => simplePair(event.target));
    return;
  }

  const start = picker(form.elements.start, '开始');
  const end = picker(form.elements.end, '归还');
  const itemBox = form.querySelector('.item-select');
  const checks = [...itemBox.querySelectorAll('input[name=items]')];
  const summary = itemBox.querySelector('[data-checked-items]');
  const info = form.querySelector('[data-period-info]');
  const submit = form.querySelector('button[value=submit]');
  const search = itemBox.querySelector('[data-item-search]');
  const next = document.createElement('button');
  next.type = 'button';
  next.className = 'table-action';
  let ranges = [];
  let maxDuration = rules.max;
  let problem = '';
  let nextTime;
  const first = ceil(rules.first);
  start.d.min = date(first);
  start.d.max = date(rules.last);
  if (!start.d.value) start.d.value = rules.preferred >= start.d.min && rules.preferred <= start.d.max
    ? rules.preferred : start.d.min;
  if (checks.some(c => c.checked)) itemBox.open = false;

  search.addEventListener('input', () => {
    for (const c of checks) {
      c.closest('div').hidden = !c.closest('label').textContent.toLowerCase().includes(search.value.trim().toLowerCase());
    }
  });
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter') event.preventDefault();
  });

  function updateItems() {
    const chosen = checks.filter(c => c.checked);
    summary.textContent = chosen.length ? chosen.map(c => c.closest('label').textContent.trim()).join('、') : '请选择物品';
    const items = chosen.map(c => rules.items[c.value]);
    problem = '';
    if (chosen.length > rules.count) problem = rules.count ? '每单最多选择 ' + rules.count + ' 件物品。' : '当前信用分不足，暂不能预约。';
    else if (items.some(item => !item)) problem = '所选物品暂不可借，请检查信用分或物品状态。';
    else if (new Set(items.map(i => i.owner)).size > 1) problem = '请选择同一出借方的物品，其他物品请另约。';
    ranges = problem ? [] : [[first, rules.last + rules.max]];
    maxDuration = rules.max;
    for (const item of items) {
      if (!ranges.length) break;
      maxDuration = Math.min(maxDuration, item.max);
      // Intersect continuous free windows across the selected physical items.
      const common = [];
      let i = 0;
      for (const [a, b] of ranges) {
        while (i < item.windows.length && item.windows[i][1] <= a) i++;
        for (let j = i; j < item.windows.length && item.windows[j][0] < b; j++) {
          const low = ceil(Math.max(a, item.windows[j][0]));
          const high = floor(Math.min(b, item.windows[j][1]));
          if (low + step <= high && low <= rules.last) common.push([low, high]);
        }
      }
      ranges = common;
    }
    if (chosen.length && !ranges.length && !problem) problem = '所选物品没有共同的可借时段，请更换物品。';
    update();
  }

  function update() {
    const base = midnight(start.d.value);
    const slots = wholeDay.filter(n => base + n <= rules.last && ranges.some(([a, b]) => a <= base + n && base + n + step <= b));
    const preferred = start.value();
    // Switching hours can leave a minute that exists only in the old hour.
    // Stay in the chosen hour whenever it still has a valid start.
    const sameHour = slots.filter(n => Math.floor(n / 60) === Number(start.h.value));
    const choicesForStart = sameHour.length ? sameHour : slots;
    const candidate = choicesForStart.find(n => n + base >= preferred);
    start.set(slots, candidate ?? choicesForStart[0]);
    const from = start.value();
    const range = ranges.find(([a, b]) => a <= from && from < b);
    submit.disabled = true;
    info.classList.add('unavailable');
    end.d.disabled = !range;
    if (!range) {
      end.d.value = '';
      end.set([], NaN);
      info.textContent = problem || (start.d.value ? '这一天没有可选的开始时间。' : '请选择开始日期。');
      const later = ranges.find(([a]) => a > base);
      if (!problem && later) {
        nextTime = later[0];
        next.textContent = '选择 ' + stamp(nextTime).slice(5).replace('T', ' ');
        info.append(next);
      }
      return;
    }
    const until = Math.min(range[1], from + maxDuration);
    end.d.min = date(from + step);
    end.d.max = date(until);
    let to = end.value();
    if (!end.d.value || end.d.value < end.d.min || end.d.value > end.d.max) {
      to = Math.min(until, from + 60);
      end.d.value = date(to);
    } else if (!Number.isFinite(to) || to <= from || to > until) {
      to = Math.max(from + step, Math.min(until, midnight(end.d.value) + Number(end.h.value) * 60));
    }
    const endBase = midnight(end.d.value);
    const choices = wholeDay.filter(n => endBase + n > from && endBase + n <= until);
    end.set(choices, to);
    const duration = end.value() - from;
    if (!(duration > 0)) {
      info.textContent = '请选择可用的归还时间。';
      return;
    }
    submit.disabled = !checks.some(c => c.checked);
    const hours = Math.floor(duration / 60);
    const rest = duration % 60;
    info.classList.remove('unavailable');
    info.textContent = submit.disabled ? '先选择物品，即可查看可借时段。' :
      '借用 ' + (hours ? hours + ' 小时 ' : '') + (rest ? rest + ' 分钟' : '') + ' · 最晚可选 ' + stamp(until).slice(5).replace('T', ' ');
  }
  next.addEventListener('click', () => {
    start.d.value = date(nextTime);
    start.set(wholeDay, nextTime);
    update();
  });
  form.elements.purpose.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      if (!submit.disabled) form.requestSubmit(submit);
    }
  });
  itemBox.addEventListener('change', updateItems);
  [start, end].forEach(p => p.wrapper.addEventListener('change', update));
  updateItems();
})();
