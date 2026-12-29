"""Versioned retrieval decisions and Redis TTL cache (no model code execution)."""
import hashlib
import json
import logging
import os
from pydantic import BaseModel, ConfigDict, Field

CORE_FIELDS = ('product', 'destination', 'brand', 'model')
OPTIONAL_FIELDS = ('specs', 'use_case')


class Policy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    extra_fields: list[str] = Field(default_factory=list, max_length=2)

    def checked(self):
        if len(set(self.extra_fields)) != len(self.extra_fields) or any(x not in OPTIONAL_FIELDS for x in self.extra_fields):
            raise ValueError('策略只允许增加 specs、use_case 检索条件')
        return self

    @property
    def fields(self):
        return (*CORE_FIELDS, *self.extra_fields)


def decide(old, new, policy, available, age):
    changed = [key for key in (*CORE_FIELDS, *OPTIONAL_FIELDS, 'budget', 'days', 'priority')
               if old.get(key) != new.get(key)]
    relevant = [key for key in changed if key in policy.fields]
    action = 'search' if relevant or not available or not 0 <= age < 900 else 'reuse'
    return {'action': action, 'changed_fields': changed,
            'reason': '检索条件变化：' + '、'.join(relevant) if relevant else
                      '候选不存在或已过期' if action == 'search' else '检索条件未变，复用有效候选'}


class ProductCache:
    def __init__(self, client=None):
        self.client = client
        self.status = 'disabled'
        self.required = os.getenv('SHOPPING_REDIS_REQUIRED', 'false').lower() == 'true'
        if client is None:
            try:
                import redis
                self.client = redis.Redis.from_url(os.getenv('REDIS_URL', 'redis://127.0.0.1:6379/0'),
                    decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
                self.client.ping()
            except Exception:
                self.client = None
                self.status = 'unavailable'
                if self.required:
                    raise ValueError('Redis 无法连接，请启动 Redis 并检查 REDIS_URL') from None
        if self.client is not None:
            self.status = 'connected'

    def key(self, profile, version):
        # All semantic fields remain in the key even when an experimental policy omits one.
        data = {k: profile.get(k) for k in (*CORE_FIELDS, *OPTIONAL_FIELDS)}
        digest = hashlib.sha256(json.dumps([version, data], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return 'shopping:products:v1:' + digest

    def get(self, key):
        if self.client is None:
            return None
        try:
            raw = self.client.get(key)
            return json.loads(raw) if raw else None
        except Exception:
            return self._failure()

    def put(self, key, value):
        if self.client is None:
            return
        try:
            self.client.setex(key, 900, json.dumps(value, ensure_ascii=False))
        except Exception:
            self._failure()

    def _failure(self):
        self.status = 'unavailable'
        if self.required:
            raise ValueError('Redis 暂时不可用，请稍后重试') from None
        logging.getLogger(__name__).warning('Shopping Redis unavailable; using session cache')
        return None
