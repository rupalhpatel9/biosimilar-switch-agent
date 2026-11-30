"""Phase 5.4: the Orchestrator's ReAct loop (LangGraph + Claude Sonnet 5.5 through LangChain).

  from switchagent.orchestrator.agent import run
  result = run('Is it safe to switch stable patients from Remicade to a biosimilar?')

Graph:  agent (Claude: thought + tool calls) -> tools (code: limits, recording) -> agent ... -> finish
  - The model decides which tool to call next (ReAct: Thought -> Action -> Observation).
  - Code decides everything that must not depend on the model: the route and plan (resolve_drug), the limits
    (steps, retries, cost, time), the stop, and the planned regulatory checks: any the model skipped are run by code
    in the finish step, so every dossier has them.
  - Every thought, tool call and observation is a step in agent.step; the final answer is a 'system' step.
Statuses: done | needs_user (name unresolved, or evidence still loading: ask the user to wait and re-run) | stopped_steps | stopped_budget | stopped_time | error.
"""
import json
import os
import time

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph

from . import tools as T
from .session import Limits, Session, get_store

DEFAULT_MODEL = 'claude-sonnet-5-5'
THINKING_BETA = 'thinking-binding-controls-2026-08-01'
PRICE = {'claude-sonnet-5-5': (2.0, 10.0), 'claude-haiku-5-5': (0.10, 0.50)}   # USD per million tokens (estimates)

from ..guardrails.injection import DATA_NOT_INSTRUCTIONS  # noqa: E402

SYSTEM = """You are the Orchestrator of a research agent that prepares evidence for a hospital Pharmacy & Therapeutics \
committee deciding whether to switch patients from a brand-name drug to a biosimilar or generic. Professional decision \
support for pharmacists; never patient-specific dosing or treatment advice.

Work in ReAct steps: write one or two short sentences of reasoning (Thought), then call one or more tools (Action), \
read the result (Observation), and continue.

Rules
1. Call resolve_drug first with the drug named in the question. If it returns next=ask_user (NEEDS_CONFIRMATION or \
NOT_FOUND), stop and ask the user which drug they mean, listing the candidates. Never pick one yourself and never \
infer a drug from symptoms.
2. resolve_drug returns the plan (route, evidence_queries, flags, gaps) and regulatory_results: the planned \
regulatory checks, already run by code from the FDA tables. Do not repeat them; call regulatory_status only for a \
fact the plan did not cover.
3. Clinical evidence: call gather_evidence once (the planned searches per indication and study design, merged). \
From its documents pick up to 5 studies for extract_and_verify (study_ids), mixing designs (randomized first) and \
indications; at most two extract_and_verify calls (each costs money unless stored). Use search_evidence for a \
specific gap (an indication without studies, a named product, a send-back).
4. Recovery: if a search is EMPTY or ALREADY_TRIED, reformulate (generic name + suffix such as infliximab-dyyb, \
product codes such as CT-P13 or SB2, synonyms such as "transition" or "non-medical switch", a narrower indication). \
If NOT_IN_CORPUS, call ensure_evidence; if it answers STARTED, INGESTING, BUSY or FAILED, do not search further: \
report the regulatory facts and the evidence gap. Act on extract_and_verify send_backs: retrieve_more_or_drop -> one targeted \
search for that fact, otherwise leave it out; drop_and_flag -> leave it out and flag it; pharmacist_review or \
recheck_source -> flag it for the pharmacist. PARTIAL facts are reported with their qualifier (given in the \
observation).
5. Use only facts from tool observations. Cite each fact: PMID for studies, "FDA Purple Book <month>" or \
"FDA Orange Book <month>" for regulatory facts. Never present a CONTRADICTED or UNSUPPORTED value as true.
6. Stop when the planned checks are done and the evidence is gathered, or when a tool says STOPPED.

7. resolve_drug also returns calculator_results, run by code: entry_timing (market entry status, date range and \
driver, caveats), savings_scenarios (benchmark prices and savings ranges) and state_rules (approved rules for PA, \
NY, CA, TX, FL). Do not repeat them. Call savings_scenarios again only to add switch-back rates that are VERIFIED \
values from studies you extracted in this run, passing their PMIDs; call state_rules with a state if the question \
names one. Report figures exactly as given: always as ranges, with the price label (a Part B payment limit is not \
acquisition cost) and its date, and say the savings defaults are unvalidated assumptions. Never compute a figure \
yourself (no multiplying, adding or converting): every figure you may state is in the calculator output, including \
cost per patient-year and savings per patient-year at each discount. A study's discontinuation rate used as a \
switch-back rate is a proxy (see switch_back_definition): say so.

8. Patient fit is screened by code after your answer, from label facts; you never see patient factors. Do not \
write a patient fit section and do not ask for patient details.

Final answer (no tool calls), in this order: Drug and route; Regulatory status (each planned check with its status \
and month); Market entry (status, date range or listing, main caveat); Clinical switching evidence (studies with \
design, size, duration, outcome, each with its verdict); Cost scenarios (price source and date, savings range per \
alternative, break-even discount where one costs more, assumptions); State substitution rules (one line per state, \
with citation); Flags for the pharmacist (send-backs, PARTIAL qualifiers, conflicts); Gaps (the plan's gaps and \
anything you could not verify). Keep it under 600 words. Do not give a switch recommendation: that is a later phase."""
SYSTEM += "\n" + DATA_NOT_INSTRUCTIONS


def _cost(model, tin, tout):
    pin, pout = PRICE.get(model, (0.0, 0.0))
    return round((tin or 0) * pin / 1e6 + (tout or 0) * pout / 1e6, 5)


def _text(msg) -> str:
    c = msg.content
    if isinstance(c, str):
        return c.strip()
    return ' '.join(b.get('text', '') for b in c if isinstance(b, dict) and b.get('type') == 'text').strip()


def _thinking(msg) -> str:
    c = msg.content
    if isinstance(c, str):
        return ''
    return ' '.join(b.get('thinking', '') for b in c if isinstance(b, dict) and b.get('type') == 'thinking').strip()


def _is_thinking_error(e) -> bool:
    t = str(e).lower()
    return 'thinking' in t and ('signature' in t or 'block' in t)


def strip_thinking(messages):
    """Copies of the messages with thinking blocks removed from AI messages (fallback after a thinking-block 400)."""
    out = []
    for m in messages:
        if isinstance(m, AIMessage) and isinstance(m.content, list) and any(
                isinstance(b, dict) and b.get('type') in ('thinking', 'redacted_thinking') for b in m.content):
            m = m.model_copy(update={'content': [b for b in m.content if not (
                isinstance(b, dict) and b.get('type') in ('thinking', 'redacted_thinking'))]})
        out.append(m)
    return out


def make_llm(model=None):
    from langchain_anthropic import ChatAnthropic
    from ..db import load_env
    load_env()
    model = model or os.environ.get('ORCHESTRATOR_MODEL', DEFAULT_MODEL)
    # No temperature and no forced tool choice: Sonnet 5.5 refuses both.
    # Thinking blocks are signed and bound to the conversation before them; if a replayed block fails that check the
    # API drops it instead of rejecting the request (beta thinking-binding-controls-2026-08-01, documented under
    # "Prefix checks on thinking blocks"). The first real run failed with that 400 before this was set.
    return ChatAnthropic(model=model, max_tokens=4000, timeout=90, max_retries=2,
                         thinking={'type': 'adaptive', 'block_binding': {'prefix_mismatch_behavior': 'drop_block'}},
                         betas=[THINKING_BETA])


EVIDENCE_TOOLS = ('ensure_evidence', 'gather_evidence', 'search_evidence', 'extract_and_verify')
LOADING = ('STARTED', 'INGESTING', 'BUSY')


def loading_evidence(session):
    """The family whose evidence is loading in the background, if a tool said so in this run; else None. The run then
    pauses (needs_user) instead of building a dossier without clinical evidence."""
    for st in reversed(session.steps):
        sm = st.summary or {}
        if st.kind == 'observation' and st.tool in EVIDENCE_TOOLS and sm.get('status') in LOADING:
            return {'family': sm.get('family') or (session.resolved or {}).get('family'), 'status': sm['status'],
                    'running': sm.get('running')}
    return None


def wait_message(session, w):
    fam = w['family']
    if w['status'] == 'BUSY':
        load = (f"Evidence for {fam} is not in the evidence store yet, and another drug ({w.get('running')}) is "
                f"loading first (one drug at a time). When that finishes, run this question again to start loading {fam}.")
    else:
        load = (f"Evidence for {fam} (PubMed abstracts, trial records, drug labels) is not in the evidence store yet. "
                "Loading has started in the background and usually takes about 5 minutes.")
    reg = sum(1 for k in session.evidence if k.startswith('regulatory:'))
    return ('**Please wait: the evidence is still loading.**\n\n' + load + '\n\nThe run has been paused so that it does '
            'not build a dossier without clinical evidence (every product would show an evidence gap and the strategy '
            'search would defer). Run the same question again once loading has finished.'
            + (f'\n\nAlready checked by code: {reg} regulatory facts from the FDA tables, prices and state rules; they '
               'are reused on the next run.' if reg else ''))


def _wants_user(session) -> bool:
    for st in reversed(session.steps):
        if st.kind == 'observation' and st.tool == 'resolve_drug':
            return (st.summary or {}).get('next') == 'ask_user' and not session.resolved
    return False


def _closable(messages):
    """Drop a trailing AI message whose tool calls were never answered (the API rejects it)."""
    msgs = list(messages)
    if msgs and isinstance(msgs[-1], AIMessage) and msgs[-1].tool_calls:
        msgs = msgs[:-1]
    return msgs


def complete_planned_checks(session, deps) -> list:
    """Run, in code, every planned regulatory check the model did not run. Returns the checks added."""
    if not session.plan:
        return []
    added = []
    for c in session.plan.get('regulatory_checks', []):
        key = f"regulatory:{c['product']}:{c['assertion']}" + (f":{c['reference']}" if c.get('reference') else '')
        if key not in session.evidence:
            T.do_regulatory_status(session, deps, c['product'], c['assertion'], c.get('reference'))
            session.add_step('system', tool='regulatory_status', args={k: v for k, v in c.items() if v},
                             summary={'note': 'planned check run by code (the model skipped it)',
                                      'status': session.evidence[key]['status']})
            added.append(key)
    return added


def build_graph(session, deps, llm):
    tools = T.make_tools(session, deps)
    by_name = {t.name: t for t in tools}
    bound = llm.bind_tools(tools)
    model_name = getattr(llm, 'model', None) or getattr(llm, 'model_name', None) or DEFAULT_MODEL

    flags = {'strip_thinking': False}

    def agent(state: MessagesState):
        if session.stop_reason():
            return {'messages': []}
        t = time.time()
        msgs = strip_thinking(state['messages']) if flags['strip_thinking'] else state['messages']
        try:
            msg = bound.invoke(msgs)
        except Exception as e:  # noqa: BLE001
            if flags['strip_thinking'] or not _is_thinking_error(e):
                raise
            flags['strip_thinking'] = True            # retry once without earlier thinking, and keep it that way
            session.add_step('system', summary={'note': 'API rejected a replayed thinking block; earlier thinking '
                                                        'blocks removed from the history for the rest of the run',
                                                'error': str(e)[:300]})
            msg = bound.invoke(strip_thinking(state['messages']))
        u = getattr(msg, 'usage_metadata', None) or {}
        tin, tout = u.get('input_tokens', 0), u.get('output_tokens', 0)
        dropped = [x for x in ((getattr(msg, 'response_metadata', None) or {}).get('input_transformations') or [])
                   if isinstance(x, dict) and x.get('type') == 'thinking_dropped']
        session.add_step('thought', summary={'text': _text(msg)[:1500], 'thinking': _thinking(msg)[:1500],
                                             'tool_calls': [c['name'] for c in msg.tool_calls],
                                             **({'thinking_dropped': len(dropped)} if dropped else {})},
                         input_tokens=tin, output_tokens=tout, cost_usd=_cost(model_name, tin, tout),
                         ms=int((time.time() - t) * 1000))
        return {'messages': [msg]}

    def run_tools(state: MessagesState):
        last = state['messages'][-1]
        out = []
        for call in last.tool_calls:
            if call['name'] not in by_name:
                obs = json.dumps({'status': 'ERROR', 'error': f"unknown tool {call['name']}"})
            else:
                obs = by_name[call['name']].invoke(call['args'])
            out.append(ToolMessage(content=obs, tool_call_id=call['id'], name=call['name']))
        return {'messages': out}

    def route(state: MessagesState):
        msgs = state['messages']
        last = msgs[-1] if msgs else None
        if isinstance(last, AIMessage) and last.tool_calls and not session.stop_reason():
            return 'tools'
        return END

    g = StateGraph(MessagesState)
    g.add_node('agent', agent)
    g.add_node('tools', run_tools)
    g.add_edge(START, 'agent')
    g.add_conditional_edges('agent', route, {'tools': 'tools', END: END})
    g.add_conditional_edges('tools', lambda state: END if loading_evidence(session) else 'agent',
                            {'agent': 'agent', END: END})
    return g.compile()


def run(question: str, indications: list = None, patient_factors: dict = None, deps=None, llm=None, store=None,
        limits: Limits = None, model: str = None, session_id: str = None, synthesize: bool = False) -> dict:
    """Run the Orchestrator once. Returns {'session_id', 'status', 'answer', 'totals', 'gaps', 'evidence', ...}."""
    from ..guardrails import screen_question
    guard = screen_question(question, endpoint='agent.run')      # Phase 11: before any storage or model call
    if guard:
        return {'session_id': None, 'status': 'blocked', 'answer': guard['message'], 'error': None,
                'totals': {'steps': 0, 'actions': 0, 'cost_usd': 0.0, 'seconds': 0}, 'gaps': [], 'evidence': {},
                'tried_queries': [], 'plan': {}, 'persisted': False, 'steps': 0, 'dossier': None,
                'guardrail': {k: v for k, v in guard.items() if k in ('blocked', 'declined')}}
    if patient_factors:                 # fixed vocabulary only (no free text, so no identifiers); fails early
        from ..screener.screen import validate
        patient_factors = validate(patient_factors)
        if not (patient_factors['allergies'] or patient_factors['prior_reaction'] or patient_factors['setting']):
            patient_factors = None
    deps = deps or T.Deps.real()
    llm = llm or make_llm(model)
    model_name = getattr(llm, 'model', None) or getattr(llm, 'model_name', None) or model or DEFAULT_MODEL
    session = Session.start(question, store=store if store is not None else get_store(), limits=limits,
                            patient_factors=patient_factors, session_id=session_id,
                            models={'orchestrator': model_name, 'extractor': os.environ.get('CLAUDE_MODEL'),
                                    'verifier': os.environ.get('VERIFIER_MODEL')})
    if indications:
        session.plan = {'indications': list(indications)}
    graph = build_graph(session, deps, llm)
    user = question + (f"\n\nIndications selected: {', '.join(indications)}" if indications else '')
    answer, status, error = '', 'done', None
    try:
        final = graph.invoke({'messages': [SystemMessage(SYSTEM), HumanMessage(user)]},
                             {'recursion_limit': 4 * session.limits.max_steps + 10})
        last = final['messages'][-1]
        answer = _text(last) if isinstance(last, AIMessage) and not last.tool_calls else ''
        stop = session.stop_reason()
        wait = loading_evidence(session)
        if wait:                                    # pause: ask the user to wait for the background load
            status, answer = 'needs_user', wait_message(session, wait)
            session.add_step('system', tool='wait_for_evidence',
                             summary={'status': 'WAITING', 'family': wait['family'], 'reason': wait['status'],
                                      'running': wait.get('running')})
        elif _wants_user(session):
            status = 'needs_user'
        elif stop and (not answer or (isinstance(last, AIMessage) and last.tool_calls)):
            status = stop
        if status == 'stopped_steps' and not answer:      # one last call, no tools: write up what was gathered
            t = time.time()
            msg = llm.invoke(_closable(final['messages']) + [HumanMessage(
                'The step limit is reached. Write the final answer now, in the required format, from the '
                'observations above only. Do not call tools.')])
            u = getattr(msg, 'usage_metadata', None) or {}
            session.add_step('thought', summary={'text': 'final answer after the step limit'},
                             input_tokens=u.get('input_tokens', 0), output_tokens=u.get('output_tokens', 0),
                             cost_usd=_cost(model_name, u.get('input_tokens', 0), u.get('output_tokens', 0)),
                             ms=int((time.time() - t) * 1000))
            answer = _text(msg)
        if status.startswith('stopped') and not answer:
            answer = ('The run stopped at a limit before a final answer. Verified so far: '
                      + '; '.join(f"{k}: {v.get('status') or v.get('verdicts')}" for k, v in session.evidence.items())
                      + '. Gaps: ' + '; '.join(g['section'] for g in session.gaps))
        added = complete_planned_checks(session, deps) if status != 'needs_user' else []
        if added:
            answer += ('\n\n[Added by code: planned regulatory checks the model did not run: '
                       + '; '.join(f"{k.split(':', 1)[1]} = {session.evidence[k]['status']}" for k in added) + ']')
    except Exception as e:  # noqa: BLE001
        status, error = 'error', f'{type(e).__name__}: {str(e)[:300]}'
        try:                                         # a failed run still returns what was verified, in code
            added = complete_planned_checks(session, deps) if session.plan else []
            answer = (f'The run ended with an error before a final answer ({type(e).__name__}). Verified so far: '
                      + '; '.join(f"{k}: {v.get('status') or v.get('verdicts')}" for k, v in session.evidence.items())
                      + '. Gaps: ' + '; '.join(g['section'] for g in session.gaps)
                      + (f' [Planned checks run by code: {len(added)}]' if added else ''))
        except Exception:  # noqa: BLE001
            pass
    session.add_step('system', summary={'final_answer': answer, 'status': status})
    dossier = None
    if synthesize and session.resolved and status not in ('needs_user', 'error'):
        # Phase 8: the Synthesizer turns the run into a dossier; the Orchestrator's answer becomes its research notes.
        # The population dossier is recorded first; patient parts are added to the returned copy only.
        from ..synthesizer.synth_pipeline import render, synthesize as synth
        try:
            pop, patient = synth(session, deps)
            dossier = dict(pop, research_notes=answer)
            if getattr(session.store, 'persistent', False):   # Phase 10: changes since the last dossier, then store
                from ..memory.reuse import remember
                remember(session, dossier)
                pop['memory'] = dossier.get('memory')
            if patient is not None:
                dossier['patient_fit'] = patient
            answer = render(pop, patient)
        except Exception as e:  # noqa: BLE001 - a failed synthesis keeps the Orchestrator's answer, stated as such
            session.add_gap('switch_strategy', f'Synthesizer failed: {type(e).__name__}: {str(e)[:200]}')
            answer = answer.rstrip() + (f'\n\n[The Synthesizer could not run ({type(e).__name__}); this is the '
                                        'Orchestrator\'s evidence summary only, with no switch strategy.]')
    # Phase 7: the patient-fit section is built by code AFTER the answer is stored, so the stored session never holds
    # patient factors or per-patient results; only the returned answer carries it.
    if session.patient_factors and session.resolved and status not in ('needs_user', 'error') and not (
            dossier and 'patient_fit' in dossier):
        from ..screener.data import screen_for_session
        try:
            answer = answer.rstrip() + '\n\n' + screen_for_session(session, deps)
        except Exception as e:  # noqa: BLE001 - a failed screen is a stated gap, never a failed run
            answer = answer.rstrip() + (f'\n\n**Patient fit**\nThe screen could not run ({type(e).__name__}: '
                                        f'{str(e)[:160]}); treat every product as UNKNOWN for this patient.')
    session.finish(status, error)
    return {'session_id': session.session_id, 'status': status, 'answer': answer, 'error': error,
            'totals': dict(session.totals, seconds=round(session.elapsed(), 1)), 'gaps': session.gaps,
            'evidence': session.evidence, 'tried_queries': session.tried_queries,
            'plan': {k: (session.plan or {}).get(k) for k in ('family', 'path', 'route', 'reference', 'flags')},
            'persisted': session.persisted, 'steps': len(session.steps), 'dossier': dossier}
