"""Correlated timings without player text, provider credentials or save IDs."""
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
import json
import logging
from time import perf_counter
from uuid import uuid4

logger = logging.getLogger(__name__)
_trace = ContextVar('dm_timing_trace', default=None)


@contextmanager
def timing_stage(name):
    token = _trace.set(uuid4().hex) if _trace.get() is None else None
    started = perf_counter()
    status, error_type = 'ok', None
    try:
        yield
    except asyncio.CancelledError:
        status = 'cancelled'
        raise
    except Exception as exc:
        status, error_type = 'error', type(exc).__name__
        raise
    finally:
        event = {'trace': _trace.get(), 'stage': name, 'status': status,
                 'elapsed_ms': round((perf_counter() - started) * 1000, 2)}
        if error_type:
            event['error_type'] = error_type
        logger.info('dm_timing %s', json.dumps(event, separators=(',', ':')))
        if token is not None:
            _trace.reset(token)


def timed_stage(name):
    def decorate(function):
        @wraps(function)
        async def measured(*args, **kwargs):
            with timing_stage(name):
                return await function(*args, **kwargs)
        return measured
    return decorate
