(() => {
  'use strict';
  document.querySelectorAll('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', event => { if (!window.confirm(form.dataset.confirm)) event.preventDefault(); });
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
      rows.lastElementChild.querySelector('input,select')?.focus();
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
