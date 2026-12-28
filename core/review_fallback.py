"""Transport-only fallback for an unavailable review endpoint."""
from time import monotonic


def temporary_failure(output,record):
    """Only switch routes if there is no evidence of an accepted generation."""
    status=record.get('http_status')
    if output or record.get('output') or record.get('usage') or record.get('finish_reason'):
        return False
    failure=record.get('transport_failure')
    return (status==429 and not failure) or (status is None and failure=='域名解析失败')


def review_call(config,prompt,pages,transport):
    from core.spending import guarded_call, init_request_runtime

    fallback=config.get('_review_fallback')
    if not fallback:return guarded_call(config,prompt,pages,transport)
    init_request_runtime(config)
    endpoint=config['url'].rstrip('/').removesuffix('/chat/completions')
    lock=config['_request_lock'];cooldowns=config['_relay_cooldowns']
    with lock:
        cooling=monotonic()<cooldowns.get(endpoint,0)
    failed=None
    if not cooling:
        output,record=guarded_call(config,prompt,pages,transport)
        if not temporary_failure(output,record):return output,record
        failed={key:record[key] for key in ('http_status','transport_failure','request_number','usage','seconds')
                if key in record}
        with lock:cooldowns[endpoint]=monotonic()+25
    config.get('_progress',lambda _:None)(f'复核中转站暂不可用，已切换到百炼 {fallback["model"]}')
    route={**config,**fallback}
    route.pop('_review_fallback',None)
    output,record=guarded_call(route,prompt,pages,transport)
    record.update(fallback_from=config.get('model'),fallback_model=fallback['model'],
                  fallback_cooldown=cooling)
    if failed is not None:record['fallback_attempt']=failed
    return output,record
