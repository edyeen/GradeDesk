import assert from 'node:assert/strict';
import test from 'node:test';
import { trialText } from '../src/gradeTrial.ts';

const sample = {
  sheet_no: 3, questions: 20, pending: 2, known_tokens: 120, cached: 0, incomplete_usage: false,
  remaining_sheets: 10, complete_sample: true, estimated_tokens: 1200, estimated_pending: 20, token_limit: 1200,
};

test('试批区分本份实测和同批新增复核量，提示达到单次限额', () => {
  const trial = trialText(sample);
  assert.match(trial.details, /第 3 份.*120 Token.*待核对 2 \/ 20 题/);
  assert.match(trial.forecast, /10 份.*1,200 Token.*20 题/);
  assert.match(trial.warning, /上限.*1,200 Token/);
  assert.equal(trialText({ ...sample, token_limit: 1201 }).warning, '');
});

test('缓存、漏报和零数值时不显示零费用或用量外推', () => {
  for (const change of [{ known_tokens: null, cached: 2 }, { known_tokens: 0, incomplete_usage: true },
    { incomplete_usage: true }, { cached: 1 }]) {
    const trial = trialText({ ...sample, ...change });
    assert.match(trial.forecast, /暂不估算 Token/);
    assert.doesNotMatch(trial.details, /\b0 Token/);
    assert.match(trial.note, /不代表免费/);
    assert.equal(trial.warning, '');
  }
});

test('续批与没有剩余作业时不推算，零疑点仍提示抽查', () => {
  for (const change of [{ complete_sample: false }, { remaining_sheets: 0 }]) {
    const trial = trialText({ ...sample, ...change });
    assert.doesNotMatch(trial.forecast, /预计/);
    assert.equal(trial.warning, '');
  }
  assert.match(trialText({ ...sample, pending: 0, estimated_pending: 0 }).forecast, /仍需抽查/);
});
