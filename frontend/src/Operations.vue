<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { api } from "./api";
type Project = {id:string;name:string;frozen:boolean};
type Entry = {
  id:string; project:string; payer:string; period:string; currency:string;
  name:string; party:string; due:number; paid:number; state:string;
  conflict:boolean; authorized:number|null; frozen:boolean; can_pay:boolean; can_receive:boolean; posting:string;
  source:string; batch:string; snapshot:string; digest:string; paid_at:string; received_at:string;
  refund_window_ends?:string|null; in_refund_window?:boolean;
};
type Desk = {
  entries:Entry[]; projects:Project[]; review:boolean;
  cases:{id:string;project:string;evidence:string;resolution:string;closed:string;can_close:boolean}[];
};
type Metrics = {
  period:string;live:number;paid:number;orders:number;aggregate_rows:number;unknown:number;
  submitted:number;released:number;received:number;first:number;saved:number;merged:number;
  invites:number;contributors:number;repeat:number;
  devices:{platform:string;device:string;views:number;starts:number;replies:number;success:number}[];
  projects:{id:string;name:string;people:{id:string;name:string}[];minutes:number;
    money:{currency:string;net:number;cost:number}[]}[];
  notes:{date:string;project:string;person:string;notes:string}[];
};
const desk=ref<Desk>(), stats=ref<Metrics>(), busy=ref(false), notice=ref("");
const period=ref(""), project=ref(""), reason=ref(""), selected=ref("");
const form=reactive({participant:"",notes:"",currency:"USD",generation:0,storage:0,adaptation:0,support:0});
const labels:Record<string,string>={reconcile:"Refund reconciliation",void:"Verified unpaid",confirmed:"Confirmed",pending:"Pending payout",paid:"Paid",received:"Receipt confirmed"};
const groups=computed(()=>Object.values((desk.value?.entries||[]).reduce((map,row)=>{
  const key=JSON.stringify([row.payer,row.party,row.currency,row.period]);
  (map[key]??=[]).push(row);
  return map;
},{} as Record<string,Entry[]>)));
const percent=(n:number,total:number)=>total?(100*n/total).toFixed(1)+"%":"—";
async function run(path?:string,data?:object){
  if(busy.value)return;
  busy.value=true;
  notice.value="";
  try{
    if(path){
      if (path.endsWith("/settle")) {
        // Retrying an identical payment must not create another transition.
        // Do not persist the uploaded proof in browser storage.
        const bytes = new TextEncoder().encode(JSON.stringify([path,data]));
        const hash = await crypto.subtle.digest("SHA-256",bytes);
        const key = Array.from(new Uint8Array(hash), b=>b.toString(16).padStart(2,"0")).join("");
        await api(path,data,key);
      } else await api(path,data);
      notice.value="Recorded";
      reason.value="";
      if(path.endsWith("interviews"))Object.assign(form,{notes:"",generation:0,storage:0,adaptation:0,support:0});
    }
    desk.value=await api<Desk>("operations");
    if(desk.value.review){
      stats.value=await api<Metrics>("metrics"+(period.value?"?period="+period.value:""));
      period.value=stats.value.period;
    }
  }catch(e){notice.value=(e as Error).message;}
  finally{busy.value=false;}
}
function close(id:string){
  const evidence=prompt("Enter ownership check, channel resolution, and basis for unfreezing");
  if(evidence?.trim())run("disputes/"+id+"/resolve",{evidence});
}
function settle(row:Entry,action:string,proof?:string){
  const amount=action==="receive"?row.paid:action==="prepare"?row.due:row.authorized;
  if(!amount)return;
  const reason=action==="confirm_unpaid"?prompt("Confirm no offline transfer occurred. Enter verification basis before paying the updated amount.")?.trim():undefined;
  if(action==="confirm_unpaid"&&!reason)return;
  if(confirm("Verify "+row.name+" · "+row.currency+" "+amount+" (minor units). This only records an offline settlement."))
    run("allocations/"+row.id+"/settle",{action,amount,proof,reason});
}
function upload(row:Entry,event:Event){
  const input=event.target as HTMLInputElement;
  const file=input.files?.[0];
  input.value="";
  if(!file)return;
  if(file.size>1000000){notice.value="Proof file must be under 1 MB";return;}
  const reader=new FileReader();
  reader.onload=()=>settle(row,row.state==="reconcile"?"confirm_paid":"pay",String(reader.result).split(",")[1]);
  reader.readAsDataURL(file);
}
onMounted(()=>run());
</script>
<template>
  <p role="status">{{busy?"Processing…":notice}}</p>
  <template v-if="desk">
    <article class="panel">
      <h2>Ownership Disputes</h2>
      <form v-if="desk.projects.length" @submit.prevent="run('projects/'+project+'/disputes',{evidence:reason})">
        <select required v-model="project" aria-label="Disputed Project">
          <option value="" disabled>Select project</option>
          <option v-for="p in desk.projects" :key="p.id" :value="p.id">{{p.name}}{{p.frozen?' · Frozen':''}}</option>
        </select>
        <input required maxlength="500" v-model.trim="reason" placeholder="Dispute reason and evidence ID (do not enter sensitive info)"/>
        <button :disabled="busy || !reason">Log Dispute &amp; Freeze Delivery/Settlement</button>
      </form>
      <section v-for="c in desk.cases" :key="c.id">
        <b>{{c.project}} · {{c.closed?'Closed':'Frozen'}}</b>
        <p>{{c.evidence}} {{c.resolution}}</p>
        <button v-if="!c.closed && c.can_close" :disabled="busy" @click="close(c.id)">Record Resolution</button>
      </section>
    </article>
    <h2>Offline Settlement</h2>
    <p>Shows official ledger items only (minor currency units). Verify each item before paying offline and upload a redacted proof.</p>
    <p v-if="!groups.length">No pending settlements or payout history.</p>
    <article class="panel" v-for="g in groups" :key="g[0].id">
      <h3>{{g[0].period}} · {{g[0].payer}} → {{g[0].name}}</h3>
      {{g[0].currency}} · Net {{g.reduce((n,r)=>n+r.due,0)}} · Paid {{g.reduce((n,r)=>n+r.paid,0)}}
      <section v-for="r in g" :key="r.id">
        <b>{{r.project}} · {{r.frozen?'Frozen · ':''}}{{r.state!=='reconcile'&&!r.due&&!r.paid?'Fully refunded':labels[r.state]}} · {{r.due}}</b>
        <p v-if="r.paid>r.due">Refunded after payout; offline recovery needed for {{r.paid-r.due}}</p>
        <details><summary>Source &amp; Proof</summary>
          Payee {{r.party}} · Batch {{r.batch}} / {{r.source}} · Posting {{r.posting}} · Snapshot {{r.snapshot}}
          <p v-if="r.paid">Paid {{r.paid}} · {{r.paid_at}} {{r.received_at}}<br/>
          <a :href="'/api/v1/allocations/'+r.id+'/proof'" target="_blank" rel="noopener">View Proof</a> SHA-256 {{r.digest}}</p>
        </details>
        <p v-if="r.conflict">Source amount/data conflict or source on hold. Settlement paused; contact a reviewer.</p>
        <p v-if="r.in_refund_window" role="status">
          Within Garmin 48-hour refund window; settlement unlocks after
          {{ r.refund_window_ends ? new Date(r.refund_window_ends).toLocaleString() : "48 hours" }}.
        </p>
        <p v-if="r.state==='reconcile'">Originally pending {{r.authorized}}; net after refund {{r.due}}. Verify the original transfer before paying again.</p>
        <nav v-if="!r.frozen && !r.conflict">
          <template v-if="r.can_pay && r.state==='reconcile'">
            <label>Already transferred original amount; upload redacted proof
              <input type="file" accept="image/jpeg,image/png" :disabled="busy || r.in_refund_window" @change="upload(r,$event)"/>
            </label>
            <button :disabled="busy" @click="settle(r,'confirm_unpaid')">Verify Unpaid</button>
          </template>
          <button v-if="r.can_pay && r.due && (r.state==='confirmed'||r.state==='void')" :disabled="busy || r.in_refund_window" @click="settle(r,'prepare')">Move to Pending Payout</button>
          <label v-if="r.can_pay && r.state==='pending'">Paid offline; upload redacted proof
            <input type="file" accept="image/jpeg,image/png" :disabled="busy || r.in_refund_window" @change="upload(r,$event)"/>
          </label>
          <button v-if="r.can_receive && r.state==='paid'" :disabled="busy" @click="settle(r,'receive')">Confirm Receipt {{r.paid}}</button>
        </nav>
      </section>
    </article>
    <article v-if="stats" class="panel">
      <h2>Pilot Review</h2>
      <input type="month" v-model="period" aria-label="Review Month" @change="run()" :disabled="busy"/>
      <p>{{stats.period}} Verified paid co-created works {{stats.paid}} · Currently live co-created works {{stats.live}}</p>
      <p>Submitted {{stats.submitted}} · Live {{stats.released}} · Verified orders {{stats.orders}} · Receipts confirmed {{stats.received}}</p>
      <p>Aggregate sales rows {{stats.aggregate_rows}} · Unknown category rows {{stats.unknown}} (neither estimates order count)</p>
      <p>Saved v1 within 24h {{stats.saved}} / {{stats.first}} · Invites accepted {{stats.invites}} · Merged {{stats.merged}} · External contributors {{stats.contributors}} · Multi-project {{stats.repeat}}</p>
      <p v-for="d in stats.devices" :key="d.platform + ':' + d.device">{{d.platform}} · {{d.device}} detail views {{d.views}} · {{d.platform==='apple'?'Add starts':'Self-reported search starts'}} {{d.starts}} · Reply coverage {{percent(d.replies,d.starts)}} · Self-reported success {{percent(d.success,d.replies)}}</p>
      <section v-for="p in stats.projects" :key="p.id">
        <b>{{p.name}} · Adaptation {{p.minutes}} min</b>
        <p v-for="m in p.money" :key="m.currency">{{m.currency}} Channel net {{m.net}} · Recorded cost {{m.cost}} · Net minus cost {{m.net-m.cost}}</p>
      </section>
      <details><summary>Log Interview &amp; New Costs (current month)</summary>
        <form @submit.prevent="run('projects/'+selected+'/interviews',form)">
          <select required v-model="selected" @change="form.participant=''"><option value="" disabled>Select project</option><option v-for="p in stats.projects" :key="p.id" :value="p.id">{{p.name}}</option></select>
          <select required v-model="form.participant"><option value="" disabled>Interviewee</option><option v-for="u in stats.projects.find(p=>p.id===selected)?.people" :key="u.id" :value="u.id">{{u.name}}</option></select>
          <textarea required maxlength="500" v-model="form.notes" placeholder="Collaboration willingness, rework causes, and suggestions"/>
          <label>Currency<input required pattern="[A-Z]{3}" v-model="form.currency"/></label>
          <label v-for="(title,k) in {generation:'Generation',storage:'Storage',adaptation:'Adaptation',support:'Support'}" :key="k">{{title}} Cost<input type="number" min="0" required v-model.number="form[k]"/></label>
          <button :disabled="busy">Save Interview</button>
        </form>
      </details>
      <p v-for="(n, i) in stats.notes" :key="`${n.date}:${n.project}:${n.person}:${i}`">{{n.project}} · {{n.person}} · {{n.date.slice(0,10)}} — {{n.notes}}</p>
    </article>
  </template>
</template>
<style scoped>
.panel{overflow-wrap:anywhere}
form{display:grid;gap:12px;margin:16px 0}
input,select,textarea{min-width:0;max-width:100%}
</style>
