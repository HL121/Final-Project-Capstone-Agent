#!/usr/bin/env python3
"""Generate English business logs and inject all events into one continuous dataset.

Run with --help. Never modifies the source snapshot. Uses pandas and pyarrow.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import datetime

import sys

import numpy as np
import pandas as pd
from background_records import replace_background

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from MCP.events.public_records import publish  # same ID policy as the Events MCP
CATALOG_DIR = HERE/'events'
DEFAULT_RATIOS = {'single_business': .40, 'multi_business': .20,
                  'collection_failure': .15, 'no_anomaly': .15,
                  'insufficient_evidence': .10}
# These are explicitly supported implementations, not arbitrary catalog handlers.
FAMILIES = {'traffic': 'channel_operations', 'conversion': 'website_release',
            'cancel': 'order_operations', 'return': 'product_quality',
            'mix': 'merchandising', 'fulfillment': 'fulfillment',
            'purchase_loss': 'instrumentation', 'session_loss': 'instrumentation',
            'channel_error': 'instrumentation'}
TEMPLATES = {'traffic': 'channel_operations_03', 'conversion': 'website_release_01',
             'cancel': 'order_operations_01', 'return': 'product_quality_01',
             'mix': 'merchandising_01', 'fulfillment': 'fulfillment_01',
             'purchase_loss': 'instrumentation_01', 'session_loss': 'instrumentation_03',
             'channel_error': 'instrumentation_04'}

def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n')

def iso(t):
    return pd.Timestamp(t).isoformat().replace('+00:00', 'Z')

def allocate(total, ratios):
    if set(ratios) != set(DEFAULT_RATIOS):
        raise ValueError('Ratios must contain exactly: ' + ', '.join(DEFAULT_RATIOS))
    if any(not math.isfinite(x) or x < 0 for x in ratios.values()) or not math.isclose(sum(ratios.values()), 1, abs_tol=1e-8):
        raise ValueError('Ratios must be finite, nonnegative and sum to 1.')
    raw = {k: total*v for k,v in ratios.items()}
    counts = {k: math.floor(v) for k,v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k]-counts[k], reverse=True)[:total-sum(counts.values())]:
        counts[k] += 1
    return counts

def load_table(base, name):
    return pd.read_parquet(base / (name+'.parquet'))

def load_events(base, start, end):
    parts=[]
    for f in sorted((base/'events').glob('*.parquet')):
        parts.append(pd.read_parquet(f, filters=[('created_at','>=',start.to_pydatetime()), ('created_at','<',end.to_pydatetime())]))
    return pd.concat(parts, ignore_index=True)

def save_events(frame, directory):
    """Write events partitioned by created_at year, like data/base/events."""
    directory.mkdir()
    for year, part in frame.groupby(frame.created_at.dt.year, sort=True):
        part.to_parquet(directory/f'{year}.parquet', index=False, compression='zstd')

def link_sessions(events, items):
    """Nearest purchase 0..180 seconds before item creation; one-to-one only."""
    purchases=events[events.event_type.eq('purchase')].sort_values('created_at')
    groups={u:g for u,g in items.groupby('user_id')}
    links=[]
    for u,g in purchases.groupby('user_id'):
        candidates=groups.get(u)
        if candidates is None: continue
        candidates=candidates.sort_values('created_at')
        times=candidates.created_at.map(lambda x: x.value).to_numpy()
        for row in g.itertuples():
            pos=np.searchsorted(times,row.created_at.value)
            if pos<len(times) and 0 <= (times[pos]-row.created_at.value)/1e9 <=180:
                item=candidates.iloc[pos]
                links.append((row.session_id,int(item.id),int(item.order_id),float((times[pos]-row.created_at.value)/1e9)))
    links=pd.DataFrame(links,columns=['session_id','item_id','order_id','distance'])
    return links.sort_values('distance').drop_duplicates('session_id').drop_duplicates('item_id')

def metric_values(tables, start, end, asof):
    o=tables['orders'];o=o[(o.created_at>=start)&(o.created_at<end)]
    it=tables['order_items'].merge(o[['order_id','status','returned_at']],on='order_id',suffixes=('_item',''))
    gross=float(it.sale_price.sum());paid=float(it.loc[it.status.ne('Cancelled'),'sale_price'].sum())
    returned=float(it.loc[it.status.eq('Returned')&it.returned_at.lt(asof),'sale_price'].sum())
    ev=tables['events']
    ids=ev.loc[(ev.created_at>=start-datetime.timedelta(days=7))&(ev.created_at<end+datetime.timedelta(days=7)),'session_id'].unique()
    subset=ev[ev.session_id.isin(ids)]
    s=subset.assign(converted=subset.event_type.eq('purchase')).groupby('session_id').agg(start=('created_at','min'),converted=('converted','max'))
    s=s[(s.start>=start)&(s.start<end)]
    active=o[o.status.ne('Cancelled')]
    costs=tables['products'].set_index('id').cost
    margin=float((it.loc[it.status.ne('Cancelled'),'sale_price']-it.loc[it.status.ne('Cancelled'),'product_id'].map(costs)).sum())
    ratio=lambda a,b: float(a/b) if b else None
    return {'gross_gmv':gross,'paid_gmv':paid,'net_gmv':paid-returned,'orders':len(active),
            'sessions':len(s),'conversion_rate':float(s.converted.mean()) if len(s) else None,
            'cancel_rate':ratio(gross-paid,gross),'return_rate':ratio(returned,paid),
            'value_per_item':ratio(gross,len(it)),'aov':ratio(paid,len(active)),
            'gross_margin':margin,'margin_rate':ratio(margin,paid)}

def changes(before, after):
    return {k:{'before':before[k],'after':after[k],
               'absolute_change':None if before[k] is None or after[k] is None else after[k]-before[k],
               'relative_change':None if before[k] in (None,0) or after[k] is None else after[k]/before[k]-1}
            for k in before}

def choose_units(values, fraction, rng):
    values=sorted(set(values));n=math.floor(len(values)*fraction)
    if not n: raise ValueError('Effect selected zero eligible units.')
    return rng.sample(values,n),len(values)

def mutate(t, links, mechanism, scope, fraction, start, end, rng, delivery_tail_days=0):
    o=t['orders'];it=t['order_items'];ev=t['events'];products=t['products']
    orders=o[(o.created_at>=start)&(o.created_at<end)]
    joined=it.merge(products[['id','category','distribution_center_id','retail_price']],left_on='product_id',right_on='id',suffixes=('','_product'))
    target=orders.order_id.tolist();eligible=0;extra={};selected=[]
    if 'category' in scope:
        target=sorted(set(target)&set(joined.loc[joined.category.eq(scope['category']),'order_id']))
    if 'distribution_center' in scope:
        centers=t['distribution_centers'];center=int(centers.loc[centers.name.eq(scope['distribution_center']),'id'].iloc[0])
        target=sorted(set(target)&set(joined.loc[joined.distribution_center_id.eq(center),'order_id']))
    sessions=ev.groupby('session_id').agg(created_at=('created_at','min'),browser=('browser','first'),session_channel=('traffic_source','first'))
    sessions=sessions[(sessions.created_at>=start)&(sessions.created_at<end)]
    for dim in ['browser','session_channel']:
        if dim in scope:sessions=sessions[sessions[dim].eq(scope[dim])]
    if mechanism in ['traffic','conversion','purchase_loss','session_loss','channel_error']:
        candidates=sessions.index.tolist()
        if mechanism in ['conversion','purchase_loss']:
            candidates=sorted(set(candidates)&set(links.loc[links.order_id.isin(o.order_id),'session_id'])&set(ev.loc[ev.event_type.eq('purchase'),'session_id']))
        selected,eligible=choose_units(candidates,fraction,rng)
        affected_orders=links.loc[links.session_id.isin(selected),'order_id'].unique().tolist()
        sibling_sessions=links.loc[links.order_id.isin(affected_orders),'session_id'].tolist()
        if mechanism=='traffic':
            t['events']=ev[~ev.session_id.isin(set(selected)|set(sibling_sessions))].copy()
        elif mechanism=='conversion':
            t['events']=ev[~(ev.session_id.isin(sibling_sessions)&ev.event_type.eq('purchase'))].copy()
        elif mechanism=='purchase_loss':
            t['events']=ev[~(ev.session_id.isin(selected)&ev.event_type.eq('purchase'))].copy()
        elif mechanism=='session_loss':t['events']=ev[~ev.session_id.isin(selected)].copy()
        else:
            channels=['Email','Adwords','Facebook','YouTube','Organic'];dest=rng.choice([x for x in channels if x!=scope['session_channel']])
            t['events'].loc[t['events'].session_id.isin(selected),'traffic_source']=dest;extra['target_channel']=dest
        if mechanism in ['traffic','conversion']:
            t['orders']=o[~o.order_id.isin(affected_orders)].copy();t['order_items']=it[~it.order_id.isin(affected_orders)].copy()
            extra['removed_order_ids']=[int(x) for x in affected_orders]
            extra['sibling_session_spillover']=len(set(sibling_sessions)-set(selected))
    elif mechanism=='mix':
        # Category feature changes sales composition by reducing whole orders of
        # other categories. No fabricated prices, SKUs or partial order mutations.
        category_orders=set(joined.loc[joined.category.eq(scope['category']),'order_id'])
        target=sorted(set(orders.order_id)-category_orders)
        selected,eligible=choose_units(target,fraction,rng)
        t['orders']=o[~o.order_id.isin(selected)].copy();t['order_items']=it[~it.order_id.isin(selected)].copy()
        sibling=links.loc[links.order_id.isin(selected),'session_id']
        t['events']=ev[~ev.session_id.isin(sibling)].copy()
        extra['implementation']='whole_order_sales_reweighting';extra['spillover']='Other categories and traffic can also change; no isolated price effect is promised.'
    else:
        eligible_orders=o[o.order_id.isin(target)]
        if mechanism=='cancel':eligible_orders=eligible_orders[eligible_orders.status.isin(['Processing','Shipped','Complete'])]
        elif mechanism=='return':eligible_orders=eligible_orders[eligible_orders.status.eq('Complete')&eligible_orders.delivered_at.notna()&eligible_orders.delivered_at.lt(end+datetime.timedelta(days=delivery_tail_days))]
        elif mechanism=='fulfillment':eligible_orders=eligible_orders[eligible_orders.shipped_at.notna()]
        selected,eligible=choose_units(eligible_orders.order_id.tolist(),fraction,rng)
        for name in ['orders','order_items']:
            frame=t[name];mask=frame.order_id.isin(selected)
            if mechanism=='cancel':
                frame.loc[mask,'status']='Cancelled'
                for col in ['shipped_at','delivered_at','returned_at']:frame.loc[mask,col]=pd.NaT
            elif mechanism=='return':
                frame.loc[mask,'status']='Returned';frame.loc[mask,'returned_at']=frame.loc[mask,'delivered_at']+datetime.timedelta(days=2)
            else:
                extra.setdefault('delay_hours',rng.randint(24,72))
                for col in ['shipped_at','delivered_at','returned_at']:
                    frame.loc[mask,col]=frame.loc[mask,col]+datetime.timedelta(hours=extra['delay_hours'])
    if mechanism=='return': extra['delivery_observation_tail_days']=delivery_tail_days
    return {'mechanism':mechanism,'target_scope':scope,'selection_fraction':fraction,'eligible_units':eligible,'selected_units':len(selected),'selected_ids':selected,**extra}

def validate(t, original, collection):
    o=t['orders'];it=t['order_items'];ev=t['events']
    assert o.order_id.is_unique and it.id.is_unique and ev.id.is_unique
    assert set(it.order_id)<=set(o.order_id)
    merged=it.merge(o,on='order_id',suffixes=('_item','_order'))
    assert merged.status_item.eq(merged.status_order).all()
    for col in ['shipped_at','delivered_at','returned_at']:
        assert (merged[col+'_item'].eq(merged[col+'_order'])|(merged[col+'_item'].isna()&merged[col+'_order'].isna())).all()
    assert o.set_index('order_id').num_of_item.eq(it.groupby('order_id').size()).all()
    for a,b in [('created_at','shipped_at'),('shipped_at','delivered_at'),('delivered_at','returned_at')]:
        mask=o[a].notna()&o[b].notna();assert o.loc[mask,a].le(o.loc[mask,b]).all()
    cancelled=o.status.eq('Cancelled')
    assert o.loc[cancelled,['shipped_at','delivered_at','returned_at']].isna().all().all()
    assert ev.groupby('session_id').browser.nunique().le(1).all()
    assert ev.groupby('session_id').traffic_source.nunique().le(1).all()
    if collection:
        pd.testing.assert_frame_equal(t['orders'],original['orders']);pd.testing.assert_frame_equal(t['order_items'],original['order_items'])

def public_record(catalog, template_id, params, eid, time, scope):
    record=next(r for f in catalog['event_types'] for r in f['records'] if r['template_id']==template_id)
    p=record['public_record_template']
    return {'event_id':eid,'event_type':p['event_type'],'title':p['title'].format(**params),'description':p['description'].format(**params),
            'start_at':iso(time),'end_at':None,'recorded_at':iso(time+datetime.timedelta(minutes=5)),
            'scope':{k:[v] for k,v in scope.items()},'source':p['source'],'source_ref':'simulated/'+eid}

def add_distractors(world, catalog):
    """Add factual competing records without inventing impact labels publicly."""
    logs = world['public_business_events']
    configs = world['private_scenario']['events']
    metadata = world.setdefault('distractors', [])
    for index, investigation in enumerate(world['investigations']):
        if investigation['design_type']=='mild_effect':
            continue
        sid = investigation['scenario_id']
        eid = sid+'_distractor'
        if any(log['event_id']==eid for log in logs):
            continue
        start = pd.Timestamp(investigation['window']['start'])
        effect = next(iter(investigation['effects']), None)
        scope = effect['target_scope'] if effect else {'browser':'Chrome'}
        if index % 3 == 0:
            # A later release cannot explain the beginning of a sustained earlier drop.
            tid = 'website_release_02'
            public_scope = {k:v for k,v in scope.items() if k=='browser'}
            params = {}
            time = start+datetime.timedelta(days=3)
            kind = 'later_onset_competitor'
        elif index % 3 == 1:
            # Same feature family, different declared browser scope.
            browser = scope.get('browser','Chrome')
            alternate = next(x for x in ['Chrome','Safari','Firefox'] if x!=browser)
            tid = 'website_release_01';params = {}
            public_scope = {'browser':alternate}
            time = start
            kind = 'different_scope_competitor'
        else:
            # A contemporaneous creative change is a plausible alternative to checkout failure.
            channel = scope.get('session_channel','Email')
            tid = 'channel_operations_05';params = {'session_channel':channel}
            public_scope = params.copy();time = start
            kind = 'different_mechanism_competitor'
        logs.append(public_record(catalog,tid,params,eid,time,public_scope))
        configs.append({'event_id':eid,'template_id':tid,'template_parameters':params,'effects':[]})
        metadata.append({'event_id':eid,'investigation_id':sid,'role':kind,
                         'injected_impact':'none','expected_handling':
                         'Test onset, scope and metric consistency. Retain uncertainty if observations cannot distinguish candidates.'})
    logs.sort(key=lambda x:(x['start_at'],x['event_id']))


def save_outputs(output, world):
    """Separate public evidence from private configuration and numeric answers."""
    import copy
    world = copy.deepcopy(world)
    catalog = json.load(open(CATALOG_DIR/'event_catalog.json'))
    replace_background(world,catalog,public_record)
    add_distractors(world,catalog)
    logs = world.pop('public_business_events')
    answers = []
    for investigation in world['investigations']:
        answer = investigation.pop('ground_truth')
        effect_answers = []
        for effect in investigation['effects']:
            effect_answers.append({'event_id':effect['event_id'],
                                   'ordered_marginal_impact':effect.pop('ordered_marginal_impact')})
        answers.append({'scenario_id':investigation['scenario_id'],
                        'design_type':investigation['design_type'],
                        'window':investigation['window'], 'effects':effect_answers, **answer})
    world['format_version'] = '4.0'
    world['visibility'] = 'author_only'
    dump(output/'simulation_config.json', world)
    dump(output/'ground_truth.json', {
        'format_version':'4.0', 'visibility':'evaluation_only',
        'mode':'continuous_shared_world', 'investigations':answers,
        'limitations':[
            'Injection measurements are not a complete question-answer benchmark.',
            'Statistical anomaly labels and unique causal contributions are not assigned.',
            'Compare agent answers with final-world data, not the original source.']})
    # Role-bearing internal IDs (case_*_distractor, background_*) never reach the public file.
    public_logs, id_map = publish(logs)
    dump(output/'records.json', {'format_version':'4.0', 'visibility':'public_evidence',
                                 'public_business_events':public_logs})
    dump(output/'event_id_map.json', {'format_version':'4.0', 'visibility':'evaluation_only',
                                      'public_to_original':id_map})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--total', type=int, default=20, help='Number of investigation windows, not log rows')
    ap.add_argument('--ratios', default=json.dumps(DEFAULT_RATIOS), help='JSON object whose five ratios sum to 1')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--base', type=Path, default=HERE.parent/'base')
    ap.add_argument('--output', type=Path, default=HERE/'generated')
    ap.add_argument('--start', default='2025-01-06', help='Earliest effect-window Monday, UTC')
    ap.add_argument('--end', default='2026-10-26', help='Latest effect-window Monday, UTC')
    ap.add_argument('--min-strength', type=float, default=.25)
    ap.add_argument('--max-strength', type=float, default=.55)
    ap.add_argument('--overridden-return-tail-days', type=int, default=0, choices=range(13), help='Extra delivery observation days for manually overridden return effects (0..12)')
    ap.add_argument('--strength-overrides', type=Path, help='JSON file mapping case IDs to mechanism selection fractions')
    ap.add_argument('--mild-total', type=int, default=6, help='Additional low-impact investigation windows')
    ap.add_argument('--plan-only', action='store_true')
    args = ap.parse_args()
    if args.mild_total < 0:
        ap.error('Mild total must be nonnegative.')
    if args.total < 1 or args.seed < 0:
        ap.error('Total must be positive and seed must be nonnegative.')
    if not 0 < args.min_strength <= args.max_strength <= 1:
        ap.error('Strength must satisfy 0 < min <= max <= 1.')
    try:
        counts = allocate(args.total, json.loads(args.ratios))
    except (ValueError, TypeError) as exc:
        ap.error(str(exc))
    overrides = {}
    if args.strength_overrides:
        try:
            overrides = json.loads(args.strength_overrides.read_text())
            if not isinstance(overrides, dict):
                raise ValueError('Overrides must be an object.')
            for case_id, mechanisms in overrides.items():
                if case_id not in {f'case_{i+1:03}' for i in range(args.total)} or not isinstance(mechanisms,dict):
                    raise ValueError('Unknown case or invalid mechanism map: '+case_id)
                for mechanism, value in mechanisms.items():
                    if mechanism not in TEMPLATES or isinstance(value,bool) or not isinstance(value,(int,float)) or not 0 < value <= 1:
                        raise ValueError('Override strengths must be finite fractions in (0, 1].')
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
    if args.plan_only:
        print(json.dumps({'primary_counts':counts,'additional_mild_windows':args.mild_total,'total_windows':args.total+args.mild_total}, indent=2))
        return
    if args.output.exists():
        ap.error('Output exists; use a new directory. Existing results are never overwritten.')
    cutoff = pd.Timestamp('2026-11-26', tz='UTC')
    weeks = [w for w in pd.date_range(args.start, args.end, freq='W-MON', tz='UTC')
             if w >= pd.Timestamp('2025-01-01', tz='UTC') and w+datetime.timedelta(days=21) <= cutoff]
    if not weeks:
        ap.error('No eligible windows with a complete week and 14-day observation tail.')
    base = args.base.resolve()
    catalog = json.load(open(CATALOG_DIR/'event_catalog.json'))
    original = {n: load_table(base, n) for n in
                ['orders', 'order_items', 'users', 'products', 'inventory_items', 'distribution_centers']}
    print('Loading one complete source snapshot...', flush=True)
    original['events'] = load_events(base, pd.Timestamp('1900-01-01', tz='UTC'), pd.Timestamp('2100-01-01', tz='UTC'))
    raw_counts = {n: len(v) for n, v in original.items()}
    # Isolate documented preexisting orphan/incomplete orders before measuring effects.
    items = original['order_items']
    items = items[items.order_id.isin(original['orders'].order_id) &
                  items.inventory_item_id.isin(original['inventory_items'].id)].copy()
    size = items.groupby('order_id').size()
    orders = original['orders']
    orders = orders[orders.order_id.map(size).eq(orders.num_of_item)].copy()
    original['orders'] = orders
    original['order_items'] = items[items.order_id.isin(orders.order_id)].copy()
    original['events'] = original['events'].copy()
    links = link_sessions(original['events'], original['order_items'])
    print(f'Linked {len(links):,} purchase sessions to order items.', flush=True)
    t = {n: v.copy() if n in ['orders', 'order_items', 'events'] else v for n,v in original.items()}
    rng = random.Random(args.seed)
    jobs = [k for k,n in counts.items() for _ in range(n)]
    rng.shuffle(jobs)
    # Keep intended no-effect controls away from actively injected windows.
    control_count = counts['no_anomaly']
    if len(weeks) <= control_count and args.total > control_count:
        ap.error('More weeks are required to separate no-effect control windows.')
    controls = rng.sample(weeks, min(control_count, len(weeks)))
    active_weeks = [w for w in weeks if w not in controls]
    pool = ['traffic']*3 + ['conversion']*3 + ['mix']*2 + ['cancel']*2 + ['return', 'fulfillment']
    rng.shuffle(pool)
    plans = []
    collection_index = 0
    for idx, kind in enumerate(jobs):
        seed = args.seed + idx*1009
        r = random.Random(seed)
        start = controls.pop() if kind == 'no_anomaly' and controls else r.choice(active_weeks or weeks)
        mechanisms = []
        if kind == 'collection_failure':
            mechanisms = [['purchase_loss', 'session_loss', 'channel_error'][collection_index % 3]]
            collection_index += 1
        elif kind != 'no_anomaly':
            mechanism = pool.pop() if pool else r.choice(['traffic','conversion','cancel','return','mix','fulfillment'])
            mechanisms = [mechanism]
            if kind == 'multi_business':
                mechanisms.append(r.choice([x for x in ['traffic','conversion','cancel','return','mix'] if x != mechanism]))
        plans.append({'scenario_id':f'case_{idx+1:03}', 'case_type':kind, 'seed':seed,
                      'start':start, 'end':start+datetime.timedelta(days=7), 'mechanisms':mechanisms})
    for plan in plans:
        unknown = set(overrides.get(plan['scenario_id'],{}))-set(plan['mechanisms'])
        if unknown:
            ap.error('Override mechanism not present in '+plan['scenario_id']+': '+', '.join(sorted(unknown)))
    mild_rng=random.Random(args.seed+51017)
    used={p['start'] for p in plans}
    mild_weeks=[w for w in weeks if all(abs((w-u).days)>=14 for u in used)]
    if len(mild_weeks)<args.mild_total:
        ap.error('Not enough separated weeks for mild-effect windows; widen dates or reduce --mild-total.')
    for i,w in enumerate(mild_rng.sample(mild_weeks,args.mild_total)):
        plans.append({'scenario_id':f'mild_{i+1:03}','case_type':'mild_effect','seed':args.seed+91017+i,'start':w,'end':w+datetime.timedelta(days=7),'mechanisms':['traffic' if i%2==0 else 'conversion']})
    plans.sort(key=lambda p: (p['start'], p['scenario_id']))
    records, public_logs, all_configs = [], [], []
    mapping = {'traffic':'traffic_volume','conversion':'purchase_completion','cancel':'order_cancellation',
               'return':'order_return','mix':'category_sales_reweighting','fulfillment':'shipping_delay',
               'purchase_loss':'purchase_event_loss','session_loss':'session_event_loss','channel_error':'channel_misclassification'}
    for execution_index, plan in enumerate(plans):
        start, end, sid, kind = plan['start'], plan['end'], plan['scenario_id'], plan['case_type']
        r = random.Random(plan['seed'])
        effects = []
        for j, mechanism in enumerate(plan['mechanisms']):
            window = t['events'][(t['events'].created_at >= start)&(t['events'].created_at < end)]
            if mechanism in ['traffic','channel_error']:
                dim = 'session_channel'; value = r.choice(window.traffic_source.value_counts().head(3).index.tolist())
            elif mechanism in ['conversion','purchase_loss','session_loss']:
                dim = 'browser'; value = r.choice(window.browser.value_counts().head(3).index.tolist())
            elif mechanism == 'fulfillment':
                dim = 'distribution_center'; value = r.choice(t['distribution_centers'].name.tolist())
            else:
                dim = 'category'; value = r.choice(['Jeans','Intimates','Accessories','Swim','Outerwear & Coats'])
            scope = {dim:str(value)}
            fraction = round(r.uniform(args.min_strength,args.max_strength),4)
            fraction = overrides.get(sid,{}).get(mechanism,fraction)
            if kind=='mild_effect':
                value=str(window.traffic_source.value_counts().index[0]) if mechanism=='traffic' else str(window.browser.value_counts().index[0])
                scope={dim:value}
                fraction=round(random.Random(plan['seed']+71).uniform(.015,.03),4)
            before = metric_values(t,start,end,cutoff)
            # Assert that an observation failure never changes the current transaction state,
            # even when earlier business events have already changed that state.
            transaction_before = {n:t[n].copy() for n in ['orders','order_items']} if kind=='collection_failure' else None
            effect = mutate(t,links,mechanism,scope,fraction,start,end,r,delivery_tail_days=args.overridden_return_tail_days if mechanism=='return' and mechanism in overrides.get(sid,{}) else 0)
            if transaction_before is not None:
                for n in transaction_before: pd.testing.assert_frame_equal(transaction_before[n],t[n])
            template_id = ('channel_operations_05' if mechanism=='traffic' else 'website_release_02') if kind=='mild_effect' else TEMPLATES[mechanism]
            eid = f'{sid}_event_{j+1:02}'
            effect.update({'event_id':eid,'template_id':template_id,
                           'effect_window':{'start':iso(start),'end':iso(end)},
                           'impact_design':'mild' if kind=='mild_effect' else 'primary',
                           'ordered_marginal_impact':changes(before,metric_values(t,start,end,cutoff))})
            effects.append(effect)
            params = {'selection_fraction':fraction}
            if mechanism=='traffic': params['operation']='remove'
            if mechanism=='conversion': params['operation']='fail_purchase'
            if mechanism=='return':
                params['return_delay_days']=2
                params['delivery_observation_tail_days']=effect['delivery_observation_tail_days']
            if mechanism=='fulfillment': params['delay_hours']=effect['delay_hours']
            if mechanism=='channel_error': params['target_channel']=effect['target_channel']
            all_configs.append({'event_id':eid,'template_id':template_id,'template_parameters':scope,
                                'effects':[{'mechanism_id':mapping[mechanism], 'target_scope':{k:[v] for k,v in scope.items()},
                                            'effect_window':{'start':iso(start),'end':iso(end)},'parameters':params}]})
            if kind!='insufficient_evidence':
                time = start+datetime.timedelta(days=1) if mechanism=='session_loss' else start
                record = public_record(catalog,template_id,scope,eid,time,scope)
                # Known scheduled end applies to a paused campaign; incident end remains unknown.
                if mechanism=='traffic': record['end_at']=iso(end)
                public_logs.append(record)
        for j in range(r.randint(2,3)):
            dim = 'browser' if j%2 else 'session_channel'
            value = r.choice(['Chrome','Safari','Firefox']) if dim=='browser' else r.choice(['Email','Adwords','Facebook','YouTube','Organic'])
            tid = 'browser_incident_06' if dim=='browser' else 'channel_operations_06'
            eid = f'{sid}_routine_{j}'
            public_logs.append(public_record(catalog,tid,{dim:value},eid,start+datetime.timedelta(hours=r.randint(0,100)),{dim:value}))
            all_configs.append({'event_id':eid,'template_id':tid,'template_parameters':{dim:value},'effects':[]})
        records.append({'scenario_id':sid,'design_type':kind,'execution_index':execution_index,
                        'window':{'start':iso(start),'end':iso(end)},'effects':effects})
        print(f'{sid}: {kind} {plan["mechanisms"]}',flush=True)
    validate(t,original,False)
    # Ground truth uses the final shared world, including all overlapping events.
    for record, plan in zip(records,plans):
        start,end = plan['start'],plan['end']
        active = [other['scenario_id'] for other in records
                  if other['effects'] and pd.Timestamp(other['window']['start']) < end
                  and pd.Timestamp(other['window']['end']) > start]
        original_metrics = metric_values(original,start,end,cutoff)
        final_metrics = metric_values(t,start,end,cutoff)
        previous = metric_values(t,start-datetime.timedelta(days=7),start,cutoff)
        record['ground_truth'] = {
            'final_world_vs_clean_source':changes(original_metrics,final_metrics),
            'final_world_previous_week':changes(previous,final_metrics),
            'overlapping_investigation_ids':active,
            'statistical_anomaly_label':None,
            'notes':['Design types describe intended coverage, not verified anomaly classifications.',
                     'The final-world comparison includes all event effects and cross-window spillover.',
                     'Ordered marginal impacts are execution-dependent, not unique causal contributions.',
                     'Missing public evidence permits localization without confirming an external root cause.']}
    args.output.mkdir(parents=True)
    data = args.output
    table_paths = {}
    import os
    for name, frame in t.items():
        if name=='events' and not frame.equals(original[name]):
            save_events(frame, data/'events')
            table_paths[name] = 'events'
        elif name in ['orders','order_items'] and not frame.equals(original[name]):
            frame.to_parquet(data/(name+'.parquet'),index=False)
            table_paths[name] = name+'.parquet'
        elif name in ['orders','order_items'] and len(original[name])!=raw_counts[name]:
            frame.to_parquet(data/(name+'.parquet'),index=False)
            table_paths[name] = name+'.parquet'
        else:
            source_path = base/'events' if name=='events' else base/(name+'.parquet')
            table_paths[name] = os.path.relpath(source_path,args.output)
    save_outputs(args.output,{
        'format_version':'3.0','mode':'continuous_shared_world','visibility':'author_only',
        'seed':args.seed,'total_investigation_windows':len(plans),'primary_investigation_windows':args.total,'mild_investigation_windows':args.mild_total,'counts':counts,
        'settings':{'ratios':json.loads(args.ratios),'start':args.start,'end':args.end,
                    'min_strength':args.min_strength,'max_strength':args.max_strength,'effect_days':7,'mild_total':args.mild_total,'strength_overrides':overrides,'overridden_return_tail_days':args.overridden_return_tail_days},
        'source':str(base),'catalog_sha256':hashlib.sha256((CATALOG_DIR/'event_catalog.json').read_bytes()).hexdigest(),
        'public_business_events':sorted(public_logs,key=lambda x:(x['start_at'],x['event_id'])),
        'private_scenario':{'scenario_id':'continuous_world','seed':args.seed,'as_of':iso(cutoff),
                            'analysis_window':{'start':iso(min(weeks)-datetime.timedelta(days=28)),
                                               'end':iso(max(weeks)+datetime.timedelta(days=21))},'events':all_configs},
        'investigations':records,
        'dataset':{'table_paths':table_paths,'path_base':'directory containing records.json',
                   'valid_analysis_end_exclusive':iso(cutoff),'source_row_counts':raw_counts,
                   'clean_baseline_row_counts':{n:len(v) for n,v in original.items()},
                   'final_row_counts':{n:len(v) for n,v in t.items()},'checks_passed':True,
                   'notes':['All investigations query the same final tables, not independent case copies.',
                            'Unchanged tables reference data/base; keep that source accessible.',
                            'Rows outside the injection period are preserved except documented consistency cleanup and linked-order spillover.',
                            'Data at and after analysis_end is retained but must not be used for analysis.',
                            'Fixed snapshot statuses do not provide historical point-in-time reconstruction.',
                            'Only public_business_events may be served to the agent; all other metadata is private.']}})
    log_count=len(json.load(open(args.output/'records.json'))['public_business_events'])
    print(f'Saved one shared dataset and {log_count} public logs to {args.output}',flush=True)

if __name__=='__main__':
    main()
