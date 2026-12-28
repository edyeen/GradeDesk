"""Exact-request reuse and per-task request/token stops. No currency estimates."""
import hashlib,json,copy,time
from contextlib import nullcontext
from concurrent.futures import Future
from threading import BoundedSemaphore, Event, RLock, Thread
from core.api_pool import ApiKeyPool, parse_keys
from core.model_response import request_options
from core.review_fallback import temporary_failure
from core.image_store import image_base64_hash
class SpendingStop(RuntimeError):pass


# urllib may be blocked waiting for headers. Only the transport may outlive a
# cancelled analysis, never the retries, cache writer or project callbacks.
_analysis_slots = BoundedSemaphore(8)


def _check_cancel(config):
    event = config.get('_cancel_event')
    if event is not None and event.is_set():
        raise SpendingStop('已取消识别')


def _transport(config, prompt, pages, transport):
    if config.get('_cancel_event') is None:
        return transport(config, prompt, pages)
    while not _analysis_slots.acquire(timeout=.05):
        _check_cancel(config)
    finished = Event()
    result = Future()

    def run():
        try:
            _check_cancel(config)
            result.set_result(transport(config, prompt, pages))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _analysis_slots.release()
            finished.set()

    try:
        Thread(target=run, name='gradedesk-analyze-request', daemon=True).start()
    except Exception:
        _analysis_slots.release()
        raise
    while not finished.wait(.05):
        _check_cancel(config)
    _check_cancel(config)
    return result.result()

def forget_response(config,key):
    with config.get('_request_lock') or nullcontext():
        config.get('_cache',{}).pop(key,None)
        if callback:=config.get('_cache_write'):callback(key,None)

def init_request_runtime(config):
    if config.get('_request_lock') is None:config['_request_lock']=RLock()
    with config['_request_lock']:
        # Allocate a task identity before grader and reviewer profiles are
        # copied. The transport sends it only to OpenCode Go inference URLs.
        from core.model_registry import opencode_session_id
        opencode_session_id(config)
        config.setdefault('_meter',{'calls':0,'tokens':0})
        config.setdefault('_cache',{})
        config.setdefault('_inflight',{})
        config.setdefault('_api_pools',{})
        config.setdefault('_relay_cooldowns',{})
        if '_request_slots' not in config:
            config['_request_slots']=BoundedSemaphore(max(1,min(64,int(config.get('grading_max_workers',6)))))
    return config


def request_stopped(config):
    with config.get('_request_lock') or nullcontext():
        return bool(config.get('_meter',{}).get('stopped'))


def request_profile(config):
    """Only settings that affect a reply, excluding credentials and task limits."""
    return {'provider': config.get('provider'), 'protocol': config.get('protocol', 'openai'),
            'thinking': config.get('thinking_mode', 'off'), 'url': config.get('url'),
            'model': config.get('model'), 'options': request_options(config)}


def signature_key(signature):
    return hashlib.sha256(json.dumps(signature, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def guarded_call(config,prompt,pages,transport):
    _check_cancel(config)
    init_request_runtime(config)
    signature={'version':2,'system':config.get('_system'),**request_profile(config),
               'prompt':prompt,'pages':[(p.get('tag'),p.get('name'),image_base64_hash(p)) for p in pages]}
    if config.get('_cache_namespace'):signature['namespace']=config['_cache_namespace']
    key=signature_key(signature)
    cache=config.setdefault('_cache',{});meter=config.setdefault('_meter',{'calls':0,'tokens':0})
    lock=config.get('_request_lock') or nullcontext()
    flights=config['_inflight']
    # Older projects included the entire route in every request key. Consult
    # that namespace only for identical requests on the original route.
    legacy_namespace = config.get('_legacy_cache_namespace')
    if legacy_namespace and key not in cache and cache:
        legacy_key = signature_key({**signature, 'namespace': legacy_namespace})
        if legacy_key in cache:
            key = legacy_key
    with lock:
        _check_cancel(config)
        if key in cache:
            saved=cache[key]
            rec=copy.deepcopy(saved['record'])
            rec.update(cached=True,seconds=0,time=time.strftime('%Y-%m-%d %H:%M:%S'),
                       usage={'prompt_tokens':0,'completion_tokens':0,'total_tokens':0},
                       request_number=meter['calls'],task_tokens=meter['tokens'],cache_key=key)
            return saved['output'],rec
        active=flights.get(key)
        if active is None:owner=flights[key]=Future()
    if active is not None:
        # A waiter shares the attempt even if its result is not cacheable.
        # Only a new, explicit call may retry after this flight has ended.
        output,shared=active.result()
        _check_cancel(config)
        rec=copy.deepcopy(shared)
        rec.update(cached=True,seconds=0,usage={'prompt_tokens':0,'completion_tokens':0,'total_tokens':0})
        return output,rec
    try:
        with config['_request_slots']:
            output,rec=network_attempts(config,prompt,pages,transport,meter,lock)
            rec['cache_key']=key
        try:
            body=output.strip()
            if body.startswith('```'):body='\n'.join(body.splitlines()[1:-1])
            good=(bool(body) if config.get('_plain_ocr') else isinstance(json.loads(body),(dict,list)))
            good=good and rec.get('finish_reason') in (None,'stop') and not rec.get('error')
            status=rec.get('http_status')
            good=good and not rec.get('transport_failure') and (status is None or 200<=status<300)
        except (ValueError,TypeError):good=False
        if good:
            with lock:
                _check_cancel(config)
                entry={'output':output,'record':copy.deepcopy(rec)}
                cache[key]=entry
                if config.get('_cache_write'):config['_cache_write'](key,entry)
        owner.set_result((output,copy.deepcopy(rec)))
        return output,rec
    except BaseException as exc:
        owner.set_exception(exc)
        raise
    finally:
        with lock:
            flights.pop(key,None)


def network_attempts(config,prompt,pages,transport,meter,lock):
    keys=parse_keys(config.get('key'))
    pool=None
    if keys:
        identity=(config.get('url','').rstrip('/').removesuffix('/chat/completions'),keys)
        with lock:
            pools=config['_api_pools']
            if identity not in pools:pools[identity]=ApiKeyPool(keys,limit_per_key=config.get('parallel_limit') or 8)
            pool=pools[identity]
    attempted=set()
    report=config.get('_pool_progress')
    def status(delta):
        if not report:return
        with lock:
            meter['active']=meter.get('active',0)+delta
            configured=config.get('_pool_key_count',len(keys))
            cooling=sum(p.summary()[1] for p in config['_api_pools'].values())
            report(meter['active'],configured,cooling)
    cancel = config.get('_cancel_event')
    while True:
        credential=pool.acquire(attempted,wait=not attempted and cancel is None) if pool else None
        # During analysis, an entire key pool may be cooling down after a 429.
        while pool and credential is None and not attempted and cancel is not None:
            if cancel.wait(.05):
                raise SpendingStop('已取消识别')
            credential = pool.acquire()
        if pool and credential is None:return output,rec
        request_config={**config,'key':credential} if pool else config
        failed=None
        try:
            with lock:
                _check_cancel(config)
                # A live feeder can deliver more sheets after the first worker copied its config.
                max_calls=meter.get('scan_call_limit',config.get('max_calls',20))
                if meter['calls']>=max_calls or meter['tokens']>=config.get('token_stop',100000):
                    meter['stopped']=True
                    limit='请求次数上限' if meter['calls']>=max_calls else '累计 token 停止线'
                    msg=f'达到本次{limit}，已停止新的付费调用。已完成请求可复用缓存。'
                    meter['stop_reason']=msg
                    raise SpendingStop(msg)
                meter['calls']+=1
                number=meter['calls']
            status(1)
            try:output,rec=_transport(request_config,prompt,pages,transport)
            finally:status(-1)
            failed=rec.get('http_status')
            with lock:
                meter['tokens']+=rec.get('usage',{}).get('total_tokens',0) or 0
                rec.update(request_number=number,task_tokens=meter['tokens'],key_failovers=len(attempted))
        finally:
            switch=pool.release(credential,failed) if pool else False
            if switch:status(0)
        if not switch or not temporary_failure(output,rec):return output,rec
        attempted.add(credential)
        if len(attempted)>=len(keys):return output,rec
