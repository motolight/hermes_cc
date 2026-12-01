// The employee route resolves worker and Pi evidence on demand. A replaced
// dossier has a different section, even when both use the same native dialog.
export async function showEmployeeWork(ctx, dialog, agent, fetchEmployee) {
  const body = dialog?.querySelector('.hcc-dialog-body');
  if (!body || ctx.demo || agent.kind !== 'profile' || !agent.profile) return;
  const section = document.createElement('section');
  section.className = 'hcc-employee-work';
  body.append(section);
  section.textContent = ctx.t('Loading assignments…', 'Загружаются назначения…');
  let record;
  try {
    record = await fetchEmployee(agent.profile);
  } catch {
    if (dialog.open && body.contains(section)) section.textContent = ctx.t('Employee details unavailable.', 'Данные сотрудника недоступны.');
    return;
  }
  if (!dialog.open || !dialog.contains(section)) return;
  const {esc, t} = ctx;
  const facts = [
    [t('Reasoning effort','Режим рассуждения'), record.reasoning],
    [t('Session tokens','Токены сессий'), record.tokens?.total == null ? null : ctx.fmt(record.tokens.total)],
    [t('Current step','Текущий шаг'), record.command],
  ].filter(([, value]) => value != null && value !== '');
  const cards = Array.isArray(record.open_cards) ? [...record.open_cards] : [];
  if (record.task?.id && !cards.some(card => card.id === record.task.id)) cards.unshift(record.task);
  section.innerHTML = (facts.length ? `<dl>${facts.map(([key,value]) => `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join('')}</dl>` : '') +
    (cards.length ? `<h3>${t('Open assignments','Открытые назначения')}</h3>${cards.map((card, index) =>
      `<button type="button" class="hcc-work-link" data-card="${index}"><span><small>${esc(card.board)}</small><strong>${esc(card.title || card.id)}</strong></span>${ctx.status(card.status)}</button>`).join('')}` : '') +
    (record.pi_jobs?.length ? `<h3>${t('Active Pi jobs','Текущие задания Pi')}</h3>${record.pi_jobs.map(job =>
      `<div class="hcc-work-job"><span>${esc(job.job_id)}</span>${ctx.status(job.status)}</div>`).join('')}` : '');
  section.onclick = event => {
    const button = event.target.closest('button[data-card]');
    const card = button && cards[Number(button.dataset.card)];
    if (card) ctx.openTask(card.board, card.id, card);
  };
}
