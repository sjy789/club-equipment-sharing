(() => {
  'use strict';
  const sharingDates = document.querySelector('[data-sharing-dates]');
  if (sharingDates) {
    const start = sharingDates.querySelector('[name=start_date]');
    const end = sharingDates.querySelector('[name=end_date]');
    const today = end.min;
    function syncDates() {
      end.min = start.value > today ? start.value : today;
      if (start.value && (!end.value || end.value < end.min)) end.value = end.min;
    }
    start.addEventListener('change', syncDates);
    if (start.value > today) end.min = start.value;
  }
  document.querySelectorAll('[data-photo-preview]').forEach(container => {
    const input = container.closest('form').elements.namedItem(container.dataset.photoPreview);
    input.addEventListener('change', () => {
      container.replaceChildren();
      for (const file of [...input.files].slice(0, 5)) {
        if (!['image/png', 'image/jpeg'].includes(file.type)) continue;
        const preview = document.createElement('img');
        preview.alt = file.name;
        const url = URL.createObjectURL(file);
        preview.onload = preview.onerror = () => URL.revokeObjectURL(url);
        preview.src = url;
        container.append(preview);
      }
    });
  });
  document.querySelectorAll('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', event => { if (!window.confirm(form.dataset.confirm)) event.preventDefault(); });
  });
  document.querySelectorAll('form[data-trust-entry]').forEach(form => {
    const {kind, booking, codes, delta, member} = form.elements;
    const update = () => {
      const manual = kind.value === 'manual';
      for (const [field, show] of [[booking, !manual], [codes, kind.value === 'loss'], [delta, manual]]) {
        field.disabled = !show;
        field.closest('label').hidden = !show;
      }
      booking.required = !manual;
      delta.required = manual;
    };
    kind.addEventListener('change', update);
    update();
    form.addEventListener('submit', event => {
      if (kind.value !== 'loss') return;
      const subject = member.selectedOptions[0].textContent;
      const items = codes.value.trim() || '本单唯一物品';
      if (!window.confirm(`确认登记丢失？\n借用人 ${subject}\n预约 ${booking.value}\n物品 ${items}\n将结束对应借用、停止催还、暂停再借并按规则计分。`)) event.preventDefault();
    });
  });
  document.querySelectorAll('[data-formset]').forEach(group => {
    const prefix = group.dataset.formset;
    const total = group.querySelector(`[name="${prefix}-TOTAL_FORMS"]`);
    const rows = group.querySelector('[data-formset-rows]');
    group.querySelector('[data-add-row]').addEventListener('click', () => {
      if (Number(total.value) >= 10) return;
      const index = Number(total.value);
      const template = group.querySelector('[data-empty-form]').innerHTML.replaceAll('__prefix__', String(index));
      rows.insertAdjacentHTML('beforeend', template);
      total.value = index + 1;
      rows.lastElementChild.dispatchEvent(new Event('formset-added', { bubbles: true }));
      rows.lastElementChild.querySelector('input:not([type=hidden]),select')?.focus();
    });
    rows.addEventListener('click', event => {
      const button = event.target.closest('[data-remove-row]');
      if (!button || rows.children.length <= 1) return;
      button.closest('.set-row').remove();
      [...rows.children].forEach((row, index) => {
        row.querySelectorAll('[name],[id],label[for]').forEach(element => {
          ['name', 'id', 'for'].forEach(attribute => {
            if (element.hasAttribute(attribute)) element.setAttribute(attribute,
              element.getAttribute(attribute).replace(new RegExp(`${prefix}-\\d+-`, 'g'), `${prefix}-${index}-`));
          });
        });
      });
      total.value = rows.children.length;
    });
  });
})();

const urgentPeriods = document.querySelector(".urgent-periods");
if (urgentPeriods) {
  const selectedItem = urgentPeriods.closest("form").elements.namedItem("item");
  selectedItem.addEventListener("change", () => {
    urgentPeriods.hidden = selectedItem.value !== urgentPeriods.dataset.item;
  });
}
