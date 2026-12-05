#!/usr/bin/env python3
"""Audit injected signals and public competing-event records; does not score an agent."""
import argparse
import json
from pathlib import Path
import math
import datetime
import pandas as pd
import generate_scenarios as g


def facts(t):
    ev=t['events']
    sessions=ev.assign(converted=ev.event_type.eq('purchase')).groupby('session_id').agg(
        start=('created_at','min'),browser=('browser','first'),session_channel=('traffic_source','first'),converted=('converted','max'))
    items=t['order_items'].merge(t['orders'][['order_id','created_at','status','returned_at','shipped_at']],on='order_id',suffixes=('_item',''))
    items=items.merge(t['products'][['id','category','distribution_center_id']],left_on='product_id',right_on='id',suffixes=('','_product'))
    centers=t['distribution_centers'].set_index('id').name
    items['distribution_center']=items.distribution_center_id.map(centers)
    return sessions,items


def measure(f, mechanism, scope, start, end, cutoff):
    sessions,items=f
    s=sessions[(sessions.start>=start)&(sessions.start<end)]
    it=items[(items.created_at>=start)&(items.created_at<end)]
    if mechanism in ['traffic','conversion','purchase_loss','session_loss','channel_error']:
        for k,v in scope.items():s=s[s[k].eq(v)]
        if mechanism in ['conversion','purchase_loss']:
            return float(s.converted.mean()) if len(s) else None,'conversion_rate'
        return float(len(s)),'sessions'
    if mechanism=='mix':
        total=it.sale_price.sum();part=it.loc[it.category.eq(scope['category']),'sale_price'].sum()
        return float(part/total) if total else None,'category_gross_gmv_share'
    for k,v in scope.items():it=it[it[k].eq(v)]
    if mechanism=='fulfillment':
        it=it.drop_duplicates('order_id');delay=(it.shipped_at-it.created_at).dt.total_seconds()/3600
        return float(delay.mean()) if delay.notna().any() else None,'mean_shipping_hours'
    if mechanism=='cancel':
        total=it.sale_price.sum();part=it.loc[it.status.eq('Cancelled'),'sale_price'].sum()
        return float(part/total) if total else None,'cancel_rate'
    paid=it[it.status.ne('Cancelled')];total=paid.sale_price.sum()
    part=paid.loc[paid.status.eq('Returned')&paid.returned_at.lt(cutoff),'sale_price'].sum()
    return float(part/total) if total else None,'return_rate'


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output',type=Path,default=Path(__file__).resolve().parent/'generated')
    args=ap.parse_args();out=args.output
    config=json.load(open(out/'simulation_config.json'));truth=json.load(open(out/'ground_truth.json'))
    logs=json.load(open(out/'records.json'))['public_business_events'];base=Path(config['source'])
    source={n:g.load_table(base,n) for n in ['orders','order_items','products','distribution_centers','inventory_items']}
    source['events']=g.load_events(base,pd.Timestamp('1900-01-01',tz='UTC'),pd.Timestamp('2100-01-01',tz='UTC'))
    it=source['order_items'];it=it[it.order_id.isin(source['orders'].order_id)&it.inventory_item_id.isin(source['inventory_items'].id)]
    o=source['orders'];o=o[o.order_id.map(it.groupby('order_id').size()).eq(o.num_of_item)]
    source['orders']=o;source['order_items']=it[it.order_id.isin(o.order_id)]
    final={}
    for n in source:
        path=(out/config['dataset']['table_paths'][n]).resolve()
        final[n]=pd.read_parquet(path) if path.is_file() or (path.is_dir() and path!=(base/'events').resolve()) else source[n]
    print('Building source and final scope-level facts...',flush=True)
    original_facts=facts(source);final_facts=facts(final)
    cutoff=pd.Timestamp(config['private_scenario']['as_of'])
    answer={r['scenario_id']:r for r in truth['investigations']}
    rows=[];directions={'traffic':-1,'conversion':-1,'purchase_loss':-1,'session_loss':-1,'channel_error':-1,'cancel':1,'return':1,'mix':1,'fulfillment':1}
    for r in config['investigations']:
        start=pd.Timestamp(r['window']['start']);end=pd.Timestamp(r['window']['end'])
        for e in r['effects']:
            before,metric=measure(original_facts,e['mechanism'],e['target_scope'],start,end,cutoff)
            after,_=measure(final_facts,e['mechanism'],e['target_scope'],start,end,cutoff)
            delta=None if before is None or after is None else after-before
            prior=[measure(final_facts,e['mechanism'],e['target_scope'],start-datetime.timedelta(weeks=w),end-datetime.timedelta(weeks=w),cutoff)[0] for w in range(1,5)]
            values=[v for v in prior if v is not None]
            mean=float(pd.Series(values,dtype=float).mean()) if values else None
            std=float(pd.Series(values,dtype=float).std(ddof=0)) if values else None
            clear=bool(after is not None and mean is not None and std is not None and directions[e['mechanism']]*(after-mean)>2*std and abs(after-mean)>1e-12)
            rows.append({'investigation_id':r['scenario_id'],'event_id':e['event_id'],'mechanism':e['mechanism'],'scope':e['target_scope'],'impact_design':e.get('impact_design','primary'),
                         'diagnostic_metric':metric,'clean_same_window':before,'final_same_window':after,'injection_difference':delta,
                         'expected_direction_visible':bool(delta is not None and directions[e['mechanism']]*delta>1e-12),
                         'prior_four_weeks_mean':mean,'prior_four_weeks_std':std,'exploratory_two_std_signal':clear,
                         'warning':'Two-standard-deviation screening with four baseline points is exploratory, not a calibrated statistical test.'})
    configs=config['private_scenario']['events'];affected=[e for e in configs if e['effects']];none=[e for e in configs if not e['effects']]
    primary_ids={e['event_id'] for e in affected};public_ids=set(json.load(open(out/'event_id_map.json'))['public_to_original'][e['event_id']] for e in logs)
    metrics=[e['selection_fraction'] for r in config['investigations'] for e in r['effects']]
    summary={'total_public_logs':len(logs),'effect_events_including_hidden':len(affected),
             'public_effect_events':len(primary_ids&public_ids),'hidden_effect_events':len(primary_ids-public_ids),
             'explicit_small_effect_events':sum(e.get('impact_design')=='mild' for r in config['investigations'] for e in r['effects']),
             'primary_effect_events':sum(e.get('impact_design','primary')=='primary' for r in config['investigations'] for e in r['effects']),
             'background_group_counts':dict(pd.Series([e['group'] for e in config.get('background_records',[])]).value_counts().items()),'no_injected_effect_public_events':len(none),
             'routine_no_effect_events':len(none)-len(config.get('distractors',[])),
             'competing_no_effect_events':len(config.get('distractors',[])),
             'effect_selection_fraction_range':[min(metrics),max(metrics)],
             'scope_effects_checked':len(rows),'expected_direction_visible':sum(r['expected_direction_visible'] for r in rows),
             'mild_signal_visible':sum(r['expected_direction_visible'] for r in rows if r['impact_design']=='mild'),
             'exploratory_two_std_signals':sum(r['exploratory_two_std_signal'] for r in rows)}
    # Validate numerical consistency with final shared-world ground truth.
    consistency=[]
    for sid,a in answer.items():
        start=pd.Timestamp(a['window']['start']);end=pd.Timestamp(a['window']['end'])
        actual=g.metric_values(final,start,end,cutoff)
        for metric,v in actual.items():
            expected=a['final_world_vs_clean_source'][metric]['after']
            if v is None or expected is None:assert v==expected
            else:assert math.isclose(v,expected,rel_tol=1e-9,abs_tol=1e-7),(sid,metric,v,expected)
        consistency.append(sid)
    report={'summary':summary,'scope_checks':rows,'aggregate_truth_consistent_windows':consistency,
            'limitations':['Effect and small-effect categories refer to configured mechanisms, not significance.',
                          'No causal confirmation is possible from a temporal event match alone.',
                          'Scope-mismatched competitors can still share data spillover; evaluate actual slices.',
                          'Later-onset competitors require daily onset checks; this audit does not prove they are excluded.',
                          'No agent has been run. This is a data-readiness audit, not attribution accuracy.']}
    g.dump(out/'diagnosability_audit.json',report)
    md=['# Data diagnosability audit','','## Event counts','', '| Category | Count |','|---|---:|']
    md.extend(f'| {k} | {v} |' for k,v in summary.items())
    md+=['','## Scope-level signals','','| Investigation | Mechanism | Metric | Clean | Final | Expected direction | Exploratory 2-SD |','|---|---|---|---:|---:|---|---|']
    for r in rows:
        md.append(f"| {r['investigation_id']} | {r['mechanism']} | {r['diagnostic_metric']} | {r['clean_same_window']:.4f} | {r['final_same_window']:.4f} | {r['expected_direction_visible']} | {r['exploratory_two_std_signal']} |")
    md+=['','## Limits','']+['- '+s for s in report['limitations']]
    (out/'diagnosability_audit.md').write_text('\n'.join(md)+'\n')
    print(json.dumps(summary,indent=2),flush=True)

if __name__=='__main__':main()
