const byId = id => document.getElementById(id);
const labels = { demo: '예시 데이터', loopback: '로컬 테스트', network: '실제 측정' };
const states = { success: '성공', partial: '부분 성공', unavailable: '해당 없음', failed: '실패' };
let settings;
let current;
let busy = false;
let comparisonRequest = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-NetDoctor': 'dashboard' },
    body: JSON.stringify(body)
  };
  const response = await fetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === 'string' ? data.detail : '요청을 처리하지 못했습니다.');
  }
  return response.json();
}

function metricCard(metric) {
  const card = element('article', undefined, 'panel metric');
  const summary = metric.summary;
  card.append(element('div', metric.label, 'metric-label'),
    element('div', summary ? summary.median.toFixed(2) + ' ' + metric.unit : '—', 'value'),
    element('div', states[metric.status] || metric.status, 'range'));
  if (summary) {
    const bars = element('div', undefined, 'samples');
    bars.setAttribute('role', 'img');
    bars.setAttribute('aria-label', metric.samples.join(', ') + ' ' + metric.unit);
    for (const value of metric.samples) {
      const bar = element('span');
      bar.style.height = Math.max(4, 100 * value / (summary.maximum || 1)) + '%';
      bar.title = value + ' ' + metric.unit;
      bars.append(bar);
    }
    card.append(bars, element('div',
      summary.minimum.toFixed(2) + '–' + summary.maximum.toFixed(2) + ' ' + metric.unit +
      ' · 표본 ' + summary.count + '개', 'range'));
  }
  if (metric.error) card.append(element('div', metric.error, 'range'));
  return card;
}

function render(result) {
  current = result;
  const analysis = result.analysis;
  byId('result').hidden = false;
  byId('scope').hidden = false;
  byId('scope').textContent = labels[result.scope];
  byId('grade').textContent = analysis.overall_label;
  byId('grade').style.color = analysis.overall_rating === 'good' ? 'var(--green)' : 'var(--yellow)';
  byId('summary').textContent = result.target_name + ' · ' + analysis.summary;
  byId('metrics').replaceChildren(...result.metrics.map(metricCard));
  byId('bottleneck').textContent = '주요 병목 추정 · ' + analysis.primary_bottleneck;
  byId('uncertainty').textContent = [analysis.uncertainty, ...result.notes].join(' ');
  byId('findings').replaceChildren(...analysis.findings.map(finding => {
    const node = element('div', undefined, 'diagnosis-box');
    const evidence = finding.evidence.map(item => item.label + ' ' +
      (item.value === null ? states[item.status] : item.value.toFixed(2) + ' ' + item.unit));
    node.append(element('strong', finding.title), element('p', finding.explanation),
      element('p', evidence.join(' · ')), element('p', finding.uncertainty));
    return node;
  }));
  byId('ratings').replaceChildren(...analysis.suitability.map(rating => {
    const row = element('div', undefined, 'service');
    const detail = element('div');
    detail.append(element('strong', rating.label), element('small', rating.assessment),
      element('small', rating.uncertainty));
    row.append(detail, element('span', rating.stars ? '★'.repeat(rating.stars) +
      '☆'.repeat(rating.maximum_stars - rating.stars) : '판단 불가', 'stars'));
    return row;
  }));
  byId('answer').textContent = '';
  byId('citations').replaceChildren();
  byId('comparison').replaceChildren();
  byId('previous').value = '';
}

function setBusy(value) {
  busy = value;
  byId('measure').disabled = busy || !settings.allow_measurement;
  byId('demo').disabled = busy;
}

async function refreshHistory() {
  const runs = await api('/api/runs');
  const select = byId('previous');
  select.replaceChildren(new Option('결과 선택', ''));
  const items = runs.map(run => {
    const title = labels[run.scope] + ' · ' + run.target_name + ' · ' +
      new Date(run.started_at).toLocaleString('ko-KR');
    if (current && current.run_id !== run.run_id && current.scope === run.scope &&
        current.target_name === run.target_name) select.add(new Option(title, run.run_id));
    const item = element('li');
    const button = element('button', title, 'field');
    button.addEventListener('click', async () => {
      if (busy) return;
      setBusy(true);
      try {
        render((await api('/api/runs/' + run.run_id)).result);
        await refreshHistory();
      } catch (error) { byId('progress').textContent = error.message; }
      finally { setBusy(false); }
    });
    item.append(button);
    return item;
  });
  byId('history').replaceChildren(...(items.length ? items : [element('li', '저장된 기록이 없습니다.')]));
}

async function start(mode) {
  setBusy(true);
  byId('progress').textContent = '진단을 시작합니다.';
  try {
    const job = await api('/api/measure', { mode });
    while (true) {
      const run = await api('/api/runs/' + job.run_id);
      if (run.status === 'complete') {
        render(run.result);
        byId('progress').textContent = '진단 완료';
        await refreshHistory();
        break;
      }
      if (run.status === 'failed') throw new Error('진단에 실패했습니다. 서버 로그를 확인하세요.');
      byId('progress').textContent = '측정 ' + run.current + ' / ' + run.total + '회';
      await new Promise(resolve => setTimeout(resolve, 350));
    }
  } catch (error) { byId('progress').textContent = error.message; }
  finally { setBusy(false); }
}

async function answer(kind, body) {
  if (!current) return;
  const runId = current.run_id;
  byId('explain').disabled = byId('ask-submit').disabled = true;
  byId('answer').textContent = '설명을 준비하고 있습니다.';
  byId('citations').replaceChildren();
  try {
    const reply = await api('/api/runs/' + runId + '/' + kind, body);
    if (current.run_id !== runId) return;
    const fallbackLabels = {
      provider_error: 'Kimi 응답 실패 · 기본 설명',
      empty_evidence: 'Kimi가 근거를 선택하지 않아 기본 설명을 표시합니다'
    };
    const source = reply.source === 'kimi' ? 'Kimi 기반' :
      (fallbackLabels[reply.fallback_reason] || '기본 설명');
    byId('answer').textContent = source + ' · ' + reply.answer + ' ' + reply.uncertainty;
    byId('citations').replaceChildren(...reply.evidence.map(item => element('li', item.text)));
  } catch (error) {
    if (current.run_id === runId) byId('answer').textContent = error.message;
  } finally { byId('explain').disabled = byId('ask-submit').disabled = false; }
}

byId('measure').addEventListener('click', () => start('measured'));
byId('demo').addEventListener('click', () => start('demo'));
byId('explain').addEventListener('click', () => answer('explanation', {}));
byId('ask').addEventListener('submit', event => {
  event.preventDefault();
  const question = byId('question').value.trim();
  if (question) answer('ask', { question });
});
byId('previous').addEventListener('change', async event => {
  const previousId = event.target.value;
  const runId = current?.run_id;
  const request = ++comparisonRequest;
  const comparison = byId('comparison');
  comparison.replaceChildren();
  if (!previousId || !runId) return;
  try {
    const previous = (await api('/api/runs/' + previousId)).result;
    if (request !== comparisonRequest || current.run_id !== runId) return;
    if (previous.target_host !== current.target_host) {
      comparison.textContent = '서로 다른 측정 대상은 비교할 수 없습니다.';
      return;
    }
    const rows = current.metrics.flatMap(metric => {
      const before = previous.metrics.find(item => item.key === metric.key)?.summary;
      if (!before || !metric.summary) return [];
      const delta = metric.summary.median - before.median;
      return [element('li', metric.label + ' · ' + before.median.toFixed(2) + ' → ' +
        metric.summary.median.toFixed(2) + ' ' + metric.unit +
        ' (' + (delta > 0 ? '+' : '') + delta.toFixed(2) + ')')];
    });
    const list = element('ul');
    list.replaceChildren(...rows);
    comparison.replaceChildren(rows.length ? list : element('p', '비교 가능한 지표가 없습니다.'));
  } catch (error) {
    if (request === comparisonRequest && current.run_id === runId) comparison.textContent = error.message;
  }
});

async function init() {
  try {
    settings = await api('/api/settings');
    byId('target').textContent = settings.target + ' · ' + settings.repetitions + '회 반복' +
      (settings.allow_measurement ? '' : ' · 예시 모드');
    byId('ai-mode').textContent = settings.llm_available
      ? 'AI 버튼을 누르면 요약 지표와 입력 질문이 Kimi에 전송됩니다.'
      : 'Kimi 키가 설정되지 않아 기본 설명을 표시합니다.';
    setBusy(false);
    byId('progress').textContent = '진단 유형을 선택하세요.';
    await refreshHistory();
  } catch (error) { byId('progress').textContent = error.message; }
}

init();
