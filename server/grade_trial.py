"""A one-sheet estimate for the current task only. Never infer usage from project history."""
from core.batching import latest_runs
from core.layout import review_issue, row_incomplete_review_reason
from core.scan_size import scan_problem
from core.spot_check import trial_remaining


def trial_usage(records, meter):
    """Include fallback attempts. Cache hits and incomplete counters cannot price a fresh sheet."""
    known = cached = calls = 0
    incomplete = False
    for record in records:
        attempts = [record]
        if isinstance(record.get('fallback_attempt'), dict):
            attempts.append(record['fallback_attempt'])
        for attempt in attempts:
            if attempt.get('cached'):
                cached += 1
                continue
            calls += 1
            if attempt.get('key_failovers'):
                incomplete = True
            usage = attempt.get('usage')
            tokens = usage.get('total_tokens') if isinstance(usage, dict) else None
            if type(tokens) is int and tokens > 0:
                known += tokens
            else:
                incomplete = True
    # The meter can include attempts without an emitted record, e.g. key failover.
    if meter.get('calls', 0) > calls or meter.get('tokens', 0) > known:
        incomplete = True
    return dict(known_tokens=known or None, cached=cached, incomplete_usage=incomplete or not (calls or cached))


def trial_summary(project, batch_id, index, run, *, mode, records, meter, token_limit, fresh):
    if not run or latest_runs(project, batch_id).get(index) is not run:
        return None
    sub = project['submissions'][index]
    if sub.get('teacher_scored') or scan_problem(sub.get('pages', [])):
        return None
    questions = {q['id']: q for q in project['questions']}
    results = run.get('results', [])
    if not results or any(
        r.get('region_stale') or r.get('answer_stale') or r.get('id') not in questions
        or r.get('region_version', 0) != questions[r['id']].get('region_version', 0)
        for r in results
    ):
        return None
    pending = sum(bool(review_issue(r) or row_incomplete_review_reason(run, r)) for r in results)
    remaining = trial_remaining(project, run)
    complete = (fresh and len(results) == len(questions) and {r['id'] for r in results} == questions.keys()
                and not any(r.get('model_request_failed') or row_incomplete_review_reason(run, r) for r in results))
    usage = trial_usage(records, meter)
    estimate = complete and bool(remaining)
    can_estimate_tokens = estimate and not usage['cached'] and not usage['incomplete_usage']
    return {
        'batch_id': batch_id, 'revision': project['revision'], 'mode': mode,
        'sheet_no': sum(s.get('batch_id') == batch_id for s in project['submissions'][:index + 1]),
        'submission_index': index, 'pending': pending, 'questions': len(results),
        'remaining_sheets': len(remaining), 'complete_sample': complete,
        'estimated_tokens': usage['known_tokens'] * len(remaining) if can_estimate_tokens else None,
        'estimated_pending': pending * len(remaining) if estimate else None,
        'token_limit': token_limit, **usage,
    }
