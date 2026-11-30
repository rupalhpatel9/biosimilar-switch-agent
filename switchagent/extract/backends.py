"""Model backends for the Extractor: one interface, three options, chosen in .env (build guide 4.4, Phase 3).

  EXTRACTOR_BACKEND=ollama             local Ollama, temperature 0; output mode schema -> json -> prompt (first that works;
                                       OLLAMA_FORMAT forces one), recorded per call as output_mode
  EXTRACTOR_BACKEND=openai_compatible  any OpenAI-compatible service (OpenRouter, Ollama Cloud, self-hosted vLLM):
                                       OPENAI_COMPAT_BASE_URL, OPENAI_COMPAT_API_KEY; response_format json_schema
  EXTRACTOR_BACKEND=anthropic          Claude (ablation 2); forced tool call whose input_schema is the record schema
  EXTRACTOR_MODEL=<model name>         e.g. qwen3.5:9b, gemma4:12b, claude-sonnet-5-5

generate(system, messages, schema) -> {'text': JSON string, 'input_tokens', 'output_tokens', 'seconds'}
messages is a list of {'role': 'user'|'assistant', 'content': str} (retries add turns). Keys are never logged.
"""
import json
import os
import time
import urllib.error
import urllib.request

from .. import db


class BackendError(RuntimeError):
    pass


def _post(url, body, headers=None, timeout=600):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise BackendError(f'HTTP {e.code} from {url.split("?")[0]}: {e.read()[:300]!r}') from None
    except urllib.error.URLError as e:
        raise BackendError(f'cannot reach {url.split("?")[0]}: {e.reason}') from None


class Ollama:
    name = 'ollama'

    def __init__(self, model):
        self.model = model
        self.host = os.environ.get('OLLAMA_HOST', 'http://127.0.0.1:11434').rstrip('/')
        self.think = os.environ.get('OLLAMA_THINK', 'false').lower() == 'true'   # thinking off: faster, JSON-only
        self._failed = set()

    # Output modes, strongest first. Some Ollama builds/models answer HTTP 501 "structured output is unavailable"
    # to format=<schema>; we then fall back. OLLAMA_FORMAT=schema|json|prompt forces one mode.
    MODES = ('schema', 'json', 'prompt')

    def _body(self, system, messages, schema, mode):
        if mode != 'schema':      # without enforcement, give the schema in the prompt (Ollama's own advice)
            system = (system + '\n\nReturn ONLY one JSON object, no other text, matching this JSON schema:\n'
                      + json.dumps(schema))
        body = {'model': self.model, 'stream': False,
                'options': {'temperature': 0, 'num_ctx': int(os.environ.get('OLLAMA_NUM_CTX', '8192'))},
                'messages': [{'role': 'system', 'content': system}] + messages, 'think': self.think}
        if mode == 'schema':
            body['format'] = schema
        elif mode == 'json':
            body['format'] = 'json'
        return body

    def _chat(self, body):
        try:
            return _post(f'{self.host}/api/chat', body)
        except BackendError as e:
            if 'think' in str(e).lower() and 'think' in body:   # model without a thinking switch
                body.pop('think')
                return _post(f'{self.host}/api/chat', body)
            raise

    def generate(self, system, messages, schema):
        forced = os.environ.get('OLLAMA_FORMAT', '').strip().lower()
        modes = [forced] if forced in self.MODES else [m for m in self.MODES if m not in self._failed]
        t0, last = time.time(), None
        for mode in modes:
            try:
                r = self._chat(self._body(system, messages, schema, mode))
            except BackendError as e:
                if 'HTTP 501' in str(e) or 'structured output' in str(e).lower() or 'format' in str(e).lower():
                    self._failed.add(mode)      # remember for the rest of the run
                    last = e
                    continue
                raise
            return {'text': r['message']['content'], 'input_tokens': r.get('prompt_eval_count'),
                    'output_tokens': r.get('eval_count'), 'seconds': round(time.time() - t0, 2),
                    'output_mode': mode}
        raise last or BackendError('no Ollama output mode worked')


class OpenAICompatible:
    name = 'openai_compatible'

    def __init__(self, model):
        self.model = model
        self.base = os.environ.get('OPENAI_COMPAT_BASE_URL', '').rstrip('/')
        self.key = os.environ.get('OPENAI_COMPAT_API_KEY', '')
        if not self.base:
            raise BackendError('OPENAI_COMPAT_BASE_URL is not set in .env')

    def generate(self, system, messages, schema):
        body = {'model': self.model, 'temperature': 0,
                'messages': [{'role': 'system', 'content': system}] + messages,
                'response_format': {'type': 'json_schema',
                                    'json_schema': {'name': 'study_record', 'schema': schema, 'strict': True}}}
        t0 = time.time()
        r = _post(f'{self.base}/chat/completions', body, {'Authorization': f'Bearer {self.key}'} if self.key else None)
        u = r.get('usage') or {}
        return {'text': r['choices'][0]['message']['content'], 'input_tokens': u.get('prompt_tokens'),
                'output_tokens': u.get('completion_tokens'), 'seconds': round(time.time() - t0, 2)}


class Anthropic:
    name = 'anthropic'

    def __init__(self, model):
        self.model = model
        if not os.environ.get('ANTHROPIC_API_KEY'):
            raise BackendError('ANTHROPIC_API_KEY is empty in .env (needed for the Claude backend)')
        import anthropic
        self.client = anthropic.Anthropic()
        self.notes = set()      # settings dropped at run time, reported with the run
        self._choice = {'type': 'tool', 'name': 'record_study'}   # remembered once a setting is rejected
        self._no_temp = False
        self.max_tokens = 4000  # the Synthesizer's generator raises this for its longer answers (Phase 8.3)

    def generate(self, system, messages, schema):
        t0 = time.time()
        kw = dict(model=self.model, max_tokens=self.max_tokens, temperature=0, system=system, messages=messages,
                  tools=[{'name': 'record_study', 'description': 'Record the extracted study fields.',
                          'input_schema': schema}],
                  tool_choice=dict(self._choice))
        if self._choice['type'] == 'auto':
            kw['system'] = system + '\n\nRecord your answer by calling the record_study tool.'
        if self._no_temp:
            kw.pop('temperature')
        for _ in range(4):      # some models reject temperature or a forced tool choice: drop that setting and retry
            try:
                msg = self.client.messages.create(**kw)
                break
            except Exception as e:  # noqa: BLE001
                err = str(e).lower()
                if 'temperature' in err and 'temperature' in kw:
                    kw.pop('temperature')
                    self._no_temp = True
                    self.notes.add('temperature not accepted; model default used')
                elif ('tool_choice' in err or 'thinking' in err) and kw['tool_choice'].get('type') != 'auto':
                    # e.g. 'tool_choice: type "tool" and "any" are not supported for this model': let the model
                    # choose; the system prompt still asks for the JSON object only, and plain-text JSON is accepted
                    kw['tool_choice'] = self._choice = {'type': 'auto'}
                    kw['system'] = system + '\n\nRecord your answer by calling the record_study tool.'
                    self.notes.add('forced tool choice not accepted; tool_choice=auto used')
                else:
                    raise BackendError(f'Anthropic API: {type(e).__name__}: {str(e)[:300]}') from None
        else:
            raise BackendError('Anthropic API: request rejected after dropping optional settings')
        block = next((b for b in msg.content if getattr(b, 'type', '') == 'tool_use'), None)
        if block is not None:
            text = json.dumps(block.input)
        else:                   # tool_choice=auto and the model answered in text: the extractor parses the JSON
            text = ''.join(getattr(b, 'text', '') for b in msg.content if getattr(b, 'type', '') == 'text')
            if not text.strip():
                raise BackendError('Claude returned neither a tool call nor text')
            self.notes.add('answered in text')
        return {'text': text, 'input_tokens': msg.usage.input_tokens,
                'output_tokens': msg.usage.output_tokens, 'seconds': round(time.time() - t0, 2),
                'stop_reason': getattr(msg, 'stop_reason', None),
                'cache_read_tokens': getattr(msg.usage, 'cache_read_input_tokens', 0) or 0,
                'cache_write_tokens': getattr(msg.usage, 'cache_creation_input_tokens', 0) or 0,
                'output_mode': 'tool' + ('(' + '; '.join(sorted(self.notes)) + ')' if self.notes else '')}


BACKENDS = {'ollama': Ollama, 'openai_compatible': OpenAICompatible, 'anthropic': Anthropic}


def get_backend(name: str = None, model: str = None):
    db.load_env()
    name = name or os.environ.get('EXTRACTOR_BACKEND', 'ollama')
    if name not in BACKENDS:
        raise BackendError(f'unknown EXTRACTOR_BACKEND {name!r}; choose from {sorted(BACKENDS)}')
    default = os.environ.get('CLAUDE_MODEL', 'claude-sonnet-5-5') if name == 'anthropic' else None
    model = model or (os.environ.get('EXTRACTOR_MODEL') if name != 'anthropic' else None) or default or 'qwen3.5:9b'
    return BACKENDS[name](model)
