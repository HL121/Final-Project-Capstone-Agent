"""Deterministic routine-background rendering, independent of injection randomness."""
import random
import datetime
import pandas as pd

QUOTAS={'routine_checks':8,'page_styles':8,'product_information':8,'campaign_creatives':7,
        'merchandising_maintenance':7,'warehouse_maintenance':7,'customer_operations':6}


def replace_background(world,catalog,render):
    main=[r for r in world['investigations'] if r['design_type']!='mild_effect']
    total=round(51*len(main)/20)
    raw={k:total*v/51 for k,v in QUOTAS.items()};counts={k:int(v) for k,v in raw.items()}
    for k in sorted(raw,key=lambda x:raw[x]-counts[x],reverse=True)[:total-sum(counts.values())]:counts[k]+=1
    remove={x['event_id'] for x in world['public_business_events'] if '_routine_' in x['event_id'] or x['event_id'].startswith('background_')}
    world['public_business_events']=[x for x in world['public_business_events'] if x['event_id'] not in remove]
    world['private_scenario']['events']=[x for x in world['private_scenario']['events'] if x['event_id'] not in remove]
    records={r['template_id']:r for f in catalog['event_types'] for r in f['records']}
    domains={'browser':['Chrome','Safari','Firefox'],'session_channel':['Email','Adwords','Facebook','YouTube','Organic'],
             'category':['Jeans','Intimates','Accessories','Swim','Outerwear & Coats'],'department':['Men','Women'],
             'distribution_center':['Memphis TN','Houston TX','Chicago IL','Los Angeles CA']}
    rng=random.Random(world['seed']+81017);metadata=[];index=0
    for group,n in counts.items():
        options=catalog['background_groups'][group]
        for j in range(n):
            tid=options[j%len(options)];r=records[tid];params={k:rng.choice(domains[k]) for k in r['parameters']}
            investigation=main[index%len(main)];eid=f'background_{index+1:03}'
            time=pd.Timestamp(investigation['window']['start'])+datetime.timedelta(hours=rng.randrange(120))
            world['public_business_events'].append(render(catalog,tid,params,eid,time,params))
            world['private_scenario']['events'].append({'event_id':eid,'template_id':tid,'template_parameters':params,'effects':[]})
            metadata.append({'event_id':eid,'group':group,'investigation_id':investigation['scenario_id'],'injected_impact':'none'})
            index+=1
    world['background_records']=metadata
