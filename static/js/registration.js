(() => {
  'use strict';
  const form = document.querySelector('[data-invitation-form]');
  if (form) {
    const kind = form.elements.namedItem('kind');
    function updateInvitationFields() {
      const personal = kind.value === 'personal';
      ['max_uses', 'bound_name', 'bound_student_id'].forEach(name => {
        const field = form.elements.namedItem(name);
        const active = name === 'max_uses' ? !personal : personal;
        field.disabled = !active;
        field.required = active;
        field.closest('[data-field]').hidden = !active;
      });
      form.querySelector('[data-group-hint]').hidden = personal;
      form.querySelector('[data-personal-hint]').hidden = !personal;
    }
    kind.addEventListener('change', updateInvitationFields);
    updateInvitationFields();
  }
  const copy = document.querySelector('[data-copy-code]');
  copy?.addEventListener('click', async () => {
    const input = document.getElementById('issued-code');
    try {
      await navigator.clipboard.writeText(input.value);
      copy.textContent = '已复制';
    } catch {
      input.select();
      copy.textContent = '已选中，请手动复制';
    }
  });
})();
