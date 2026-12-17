<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { api } from "./api";
type Project = {id:string;name:string;frozen:boolean};
type Entry = {
  id:string; project:string; payer:string; period:string; currency:string;
  name:string; party:string; due:number; paid:number; state:string;
  conflict:boolean; authorized:number|null; frozen:boolean; can_pay:boolean; can_receive:boolean; posting:string;
  source:string; batch:string; snapshot:string; digest:string; paid_at:string; received_at:string;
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
const form=reactive({participant:"",notes:"",currency:"CNY",generation:0,storage:0,adaptation:0,support:0});
const labels:Record<string,string>={reconcile:"退款待核对",void:"已核实未转账",confirmed:"已确认",pending:"待支付",paid:"已支付",received:"收款已确认"};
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
      notice.value="已记录";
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
  const evidence=prompt("填写权属核验、渠道处理结果与解除冻结依据");
  if(evidence?.trim())run("disputes/"+id+"/resolve",{evidence});
}
function settle(row:Entry,action:string,proof?:string){
  const amount=action==="receive"?row.paid:action==="prepare"?row.due:row.authorized;
  if(!amount)return;
  const reason=action==="confirm_unpaid"?prompt("确认未发生线下转账。请填写核实依据，完成后才可按新金额付款。")?.trim():undefined;
  if(action==="confirm_unpaid"&&!reason)return;
  if(confirm("核对 "+row.name+" · "+row.currency+" "+amount+"（最小单位）。此操作只登记线下结算。"))
    run("allocations/"+row.id+"/settle",{action,amount,proof,reason});
}
function upload(row:Entry,event:Event){
  const input=event.target as HTMLInputElement;
  const file=input.files?.[0];
  input.value="";
  if(!file)return;
  if(file.size>1000000){notice.value="凭证限 1 MB";return;}
  const reader=new FileReader();
  reader.onload=()=>settle(row,row.state==="reconcile"?"confirm_paid":"pay",String(reader.result).split(",")[1]);
  reader.readAsDataURL(file);
}
onMounted(()=>run());
</script>
<template>
  <p role="status">{{busy?"正在处理…":notice}}</p>
  <template v-if="desk">
    <article class="panel">
      <h2>权属争议</h2>
      <form v-if="desk.projects.length" @submit.prevent="run('projects/'+project+'/disputes',{evidence:reason})">
        <select required v-model="project" aria-label="争议作品">
          <option value="" disabled>选择作品</option>
          <option v-for="p in desk.projects" :key="p.id" :value="p.id">{{p.name}}{{p.frozen?' · 已冻结':''}}</option>
        </select>
        <input required maxlength="500" v-model.trim="reason" placeholder="争议原因与证据编号，请勿填写敏感信息"/>
        <button :disabled="busy || !reason">登记并冻结交付与结算</button>
      </form>
      <section v-for="c in desk.cases" :key="c.id">
        <b>{{c.project}} · {{c.closed?'已结案':'冻结中'}}</b>
        <p>{{c.evidence}} {{c.resolution}}</p>
        <button v-if="!c.closed && c.can_close" :disabled="busy" @click="close(c.id)">登记处理结果</button>
      </section>
    </article>
    <h2>线下结算</h2>
    <p>仅展示正式账，金额为最小货币单位。请逐笔核对后线下付款，并上传脱敏凭证。</p>
    <p v-if="!groups.length">暂无待结算或历史付款。</p>
    <article class="panel" v-for="g in groups" :key="g[0].id">
      <h3>{{g[0].period}} · {{g[0].payer}} → {{g[0].name}}</h3>
      {{g[0].currency}} · 净额 {{g.reduce((n,r)=>n+r.due,0)}} · 已付 {{g.reduce((n,r)=>n+r.paid,0)}}
      <section v-for="r in g" :key="r.id">
        <b>{{r.project}} · {{r.frozen?'冻结中 · ':''}}{{r.state!=='reconcile'&&!r.due&&!r.paid?'已全退':labels[r.state]}} · {{r.due}}</b>
        <p v-if="r.paid>r.due">已付后退款，需线下核对追回 {{r.paid-r.due}}</p>
        <details><summary>来源与凭证</summary>
          收款人 {{r.party}} · 批次 {{r.batch}} / {{r.source}} · 入账 {{r.posting}} · 快照 {{r.snapshot}}
          <p v-if="r.paid">实付 {{r.paid}} · {{r.paid_at}} {{r.received_at}}<br/>
          <a :href="'/api/v1/allocations/'+r.id+'/proof'" target="_blank" rel="noopener">查看凭证</a> SHA-256 {{r.digest}}</p>
        </details>
        <p v-if="r.conflict">来源金额或信息冲突，或来源已暂缓。结算暂停，请联系复核员。</p>
        <p v-if="r.state==='reconcile'">原待支付 {{r.authorized}}，退款后净额 {{r.due}}。请先核实原转账，切勿重复付款。</p>
        <nav v-if="!r.frozen && !r.conflict">
          <template v-if="r.can_pay && r.state==='reconcile'">
            <label>已按原金额转账，补传脱敏凭证
              <input type="file" accept="image/jpeg,image/png" :disabled="busy" @change="upload(r,$event)"/>
            </label>
            <button :disabled="busy" @click="settle(r,'confirm_unpaid')">核实未转账</button>
          </template>
          <button v-if="r.can_pay && r.due && (r.state==='confirmed'||r.state==='void')" :disabled="busy" @click="settle(r,'prepare')">转待支付</button>
          <label v-if="r.can_pay && r.state==='pending'">已线下付款，上传脱敏凭证
            <input type="file" accept="image/jpeg,image/png" :disabled="busy" @change="upload(r,$event)"/>
          </label>
          <button v-if="r.can_receive && r.state==='paid'" :disabled="busy" @click="settle(r,'receive')">核实已收款 {{r.paid}}</button>
        </nav>
      </section>
    </article>
    <article v-if="stats" class="panel">
      <h2>试点复盘</h2>
      <input type="month" v-model="period" aria-label="复盘月份" @change="run()" :disabled="busy"/>
      <p>{{stats.period}} 已核实付费共创作品 {{stats.paid}} · 当前在售共创作品 {{stats.live}}</p>
      <p>送审 {{stats.submitted}} 款 · 上线 {{stats.released}} 款 · 核实订单 {{stats.orders}} 笔 · 收款确认 {{stats.received}} 笔</p>
      <p>汇总销售 {{stats.aggregate_rows}} 行 · 口径未知 {{stats.unknown}} 行（均不推算订单数）</p>
      <p>24 小时内保存首版 {{stats.saved}} / {{stats.first}} · 接受邀请 {{stats.invites}} · 采纳 {{stats.merged}} · 外部贡献者 {{stats.contributors}} · 跨项目 {{stats.repeat}}</p>
      <p v-for="d in stats.devices" :key="d.platform + ':' + d.device">{{d.platform}} · {{d.device}} 设备详情 {{d.views}} · {{d.platform==='apple'?'开始添加':'自报开始搜索'}} {{d.starts}} · 回复覆盖 {{percent(d.replies,d.starts)}} · 自报成功 {{percent(d.success,d.replies)}}</p>
      <section v-for="p in stats.projects" :key="p.id">
        <b>{{p.name}} · 适配 {{p.minutes}} 分钟</b>
        <p v-for="m in p.money" :key="m.currency">{{m.currency}} 渠道净额 {{m.net}} · 登记成本 {{m.cost}} · 净额减成本 {{m.net-m.cost}}</p>
      </section>
      <details><summary>记录访谈与新增成本（计入当前月）</summary>
        <form @submit.prevent="run('projects/'+selected+'/interviews',form)">
          <select required v-model="selected" @change="form.participant=''"><option value="" disabled>选择作品</option><option v-for="p in stats.projects" :key="p.id" :value="p.id">{{p.name}}</option></select>
          <select required v-model="form.participant"><option value="" disabled>受访作者</option><option v-for="u in stats.projects.find(p=>p.id===selected)?.people" :key="u.id" :value="u.id">{{u.name}}</option></select>
          <textarea required maxlength="500" v-model="form.notes" placeholder="合作意愿、返工原因与改进建议"/>
          <label>币种<input required pattern="[A-Z]{3}" v-model="form.currency"/></label>
          <label v-for="(title,k) in {generation:'生成',storage:'存储',adaptation:'适配',support:'支持'}" :key="k">{{title}}成本<input type="number" min="0" required v-model.number="form[k]"/></label>
          <button :disabled="busy">保存回访</button>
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
