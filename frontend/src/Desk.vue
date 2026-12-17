<script setup lang="ts">
import { ref, onMounted, reactive } from "vue";
import Operations from "./Operations.vue";
import { api } from "./api";
type Candidate = {
  release: string;
  relist_of: string | null;
  snapshot: string;
  name: string;
  version: string;
  platform: string;
  publisher: string;
  region: string;
};
type Submission = Candidate & {
  id: string;
  listing: string;
  slug: string;
  state: string;
  evidence: string;
  external_id: string;
  decision: string;
  withdrawal: string;
  channel_start: string | null;
  channel_end: string | null;
  channel_proof: string;
  digest: string;
  artifact: string;
  review: boolean;
  withdraw: boolean;
};
type Batch = {
  id: string;
  publisher: string;
  period: string;
  currency: string;
  created: string;
  simulation: boolean;
};
type Line = {
  id: string;
  posting: string | null;
  original?: string;
  category?: string;
  fee?: string;
  number: number;
  source: string;
  external_id: string;
  region: string;
  sold_at: string;
  net_minor: number;
  status: string;
  can_dismiss: boolean;
  hold_batch: string | null;
  reason: string;
  snapshot: string | null;
  version: string;
  reference: string;
};
type Preview = Batch & {
  lines: Line[];
  review: boolean;
  total: number;
  pending: number;
  posted: number;
  duplicates: number;
  file_hash: string;
  digest: string;
};
type Statement = Batch & {
  total: number;
  lines: {
    posting: string;
    original?: string;
    source: string;
    batch: string;
    snapshot: string;
    digest: string;
    name: string;
    version: string;
    net: number;
    fee: number;
    bps: number;
    amount: number;
  }[];
};
const tabs = ["发行审核", "渠道对账", "我的账单","结算与争议"];
const tab = ref(0),
  busy = ref(false),
  notice = ref(""),
  sim = ref(false);
const desk = ref<{ candidates: Candidate[]; submissions: Submission[] }>();
const imports = ref<{
  publishers: string[];
  header: string;
  batches: Batch[];
}>();
const batch = ref<Preview>();
const bills = ref<Statement[]>([]);
const form = reactive({
  publisher: "",
  period: "",
  currency: "CNY",
  simulation: true,
  csv: "",
});
const evidence = reactive<Record<string, string>>({}),
  external = reactive<Record<string, string>>({});
const starts = reactive<Record<string, string>>({}),
  ends = reactive<Record<string, string>>({});
const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
function timestamp(value?: string) {
  return value ? new Date(value).toISOString() : undefined;
}
function confirmPeriod(r: Submission) {
  const reason = prompt("填写渠道时间核验依据");
  if (reason?.trim())
    mutate("submissions/" + r.id + "/channel", {
      channel_start: r.channel_start ? undefined : timestamp(starts[r.id]),
      channel_end: timestamp(ends[r.id]),
      reason,
    });
}
const states: Record<string, string> = {
  reviewing: "待核验",
  live: "已上线",
  rejected: "已驳回",
  withdrawn: "已撤回",
  replaced: "历史版本",
};
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  notice.value = "";
  try {
    await action();
  } catch (e) {
    notice.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
const revision = ref(0);
async function refresh() {
  if (tab.value===3) revision.value++;
  if (tab.value === 0) desk.value = await api("publishing");
  if (tab.value === 1) {
    imports.value = await api("imports");
    form.publisher ||= imports.value?.publishers[0] || "";
  }
  if (tab.value === 2) {
    bills.value = [];
    bills.value = (
      await api<{ groups: Statement[] }>(
        "me/statements?simulation=" + Number(sim.value),
      )
    ).groups;
  }
}
function mutate(path: string, data: object) {
  run(async () => {
    await api(path, data);
    await refresh();
    notice.value = "已更新";
  });
}
function decide(r: Submission, action: string) {
  const reason = prompt(
    action === "withdraw"
      ? "撤回站内入口，请记录原因及外部撤回进度"
      : action === "accept"
        ? "确认主体资格、授权、终包摘要、隐私及真机实测，华为已在售或 Apple 已在 iPhone Safari 成功添加。填写核验依据"
        : "请填写驳回理由",
  );
  if (!reason?.trim()) return;
  if (action === "withdraw")
    mutate("listings/" + r.listing + "/withdraw", { submission: r.id, reason });
  else
    mutate("submissions/" + r.id + "/verify", {
      accept: action === "accept",
      channel_start: action === "accept" ? timestamp(starts[r.id]) : undefined,
      previous_end: action === "accept" ? timestamp(ends[r.id]) : undefined,
      reason,
    });
}
function pick(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  form.csv = "";
  if (file)
    run(async () => {
      if (file.size > 400000) throw Error("文件过大，请拆分报表");
      form.csv = new TextDecoder("utf-8", {
        fatal: true,
        ignoreBOM: true,
      }).decode(await file.arrayBuffer());
    });
}
function review(b: Preview, l: Line, accept: boolean, resume = false, dismiss = false) {
  const reason = prompt(
    dismiss ? "仅当原入账正确、当前行系错报时排除。填写渠道更正依据，操作将保留原始报表。" : resume
      ? "填写恢复复核依据"
      : accept
        ? "已核对原件及解析摘要，填写复核依据"
        : "填写暂缓原因",
  );
  if (!reason?.trim()) return;
  run(async () => {
    batch.value = await api("imports/" + b.id + "/review", {
      line: l.id,
      category: l.category,
      original: accept && l.net_minor<0 ? l.original : undefined,
      return_fee: l.fee ? l.fee==="yes" : undefined,
      resume, dismiss,
      reference: l.reference,
      reason,
      accept,
      snapshot: l.snapshot,
      file_hash: b.file_hash,
      digest: b.digest,
    });
  });
}
function open(id: string) {
  run(async () => {
    batch.value = await api("imports/" + id);
  });
}
function upload() {
  run(async () => {
    batch.value = await api("imports", form);
    await refresh();
  });
}
onMounted(() => run(refresh));
</script>
<template>
  <section class="desk">
    <div class="row">
      <h1>发行与收益</h1>
      <button :disabled="busy" @click="run(refresh)">刷新列表</button>
    </div>
    <nav>
      <button
        v-for="(name, i) in tabs"
        :key="name"
        :class="{ primary: tab === i }"
        :disabled="busy"
        @click="
          tab = i;
          batch = undefined;
          run(refresh);
        "
      >
        {{ name }}
      </button>
    </nav>
    <p role="status" v-if="notice || busy">{{ busy ? "正在处理…" : notice }}</p>
    <template v-if="tab === 0 && desk">
      <p>仅已签署并取得项目发行资格的账号可提交。审核通过前保留原有入口。</p>
      <article class="panel" v-for="c in desk.candidates" :key="c.snapshot">
        <h2>{{ c.name }} · {{ c.platform }} v{{ c.version }}</h2>
        <p>{{ c.publisher }} / {{ c.region }} · 已共同签署</p>
        <form
          @submit.prevent="
            mutate('releases/' + c.release + '/submit', {
              snapshot: c.snapshot,
              relist_of: c.relist_of,
              external_id: external[c.snapshot],
              evidence: evidence[c.snapshot],
            })
          "
        >
          <input
            required
            maxlength="100"
            v-model="external[c.snapshot]"
            :placeholder="
              c.platform === 'apple' ? '配置登记编号' : '华为渠道作品 ID'
            "
          />
          <input
            required
            maxlength="500"
            v-model="evidence[c.snapshot]"
            placeholder="上架回执或 Safari 添加实测证据编号"
          />
          <button class="primary" :disabled="busy">
            {{ c.relist_of ? "按原条款重新送审" : "提交核验" }}
          </button>
        </form>
      </article>
      <p v-if="!desk.candidates.length && !desk.submissions.length">
        暂无可提交的版本或审核记录。
      </p>
      <article class="panel" v-for="r in desk.submissions" :key="r.id">
        <div class="row">
          <h2>{{ r.name }} · {{ r.platform }} v{{ r.version }}</h2>
          <strong>{{ states[r.state] }}</strong>
        </div>
        <p>
          {{ r.publisher }} · {{ r.region }} · {{ r.external_id }}<br />{{
            r.evidence
          }}<br />{{ r.decision }} {{ r.withdrawal }}
        </p>
        <details>
          <summary>核对摘要</summary>
          签署 {{ r.digest }}<br />终包 {{ r.artifact }}
        </details>
        <template v-if="r.platform === 'huawei' && r.state !== 'rejected'">
          <p v-if="r.channel_start">
            渠道生效 {{ new Date(r.channel_start).toLocaleString() }} ·
            {{
              r.channel_end
                ? new Date(r.channel_end).toLocaleString()
                : r.state === "live"
                  ? "生效中"
                  : "结束时间待核验"
            }}
            {{ localZone }}<br />{{ r.channel_proof }}
          </p>
          <div
            v-if="
              r.review &&
              (!r.channel_start || (r.state !== 'live' && !r.channel_end))
            "
          >
            <small>请按 {{ localZone }} 填写渠道回执时间</small>
            <label v-if="!r.channel_start"
              >实际生效时间
              <input type="datetime-local" step="1" v-model="starts[r.id]"
            /></label>
            <label v-if="r.state !== 'live'"
              >{{
                r.state === "reviewing"
                  ? "旧版结束时间（同一作品连续切换时可留空）"
                  : "实际结束时间"
              }}
              <input type="datetime-local" step="1" v-model="ends[r.id]"
            /></label>
            <button
              v-if="r.state !== 'reviewing'"
              :disabled="busy"
              @click="confirmPeriod(r)"
            >
              核验渠道时间
            </button>
          </div>
        </template>
        <nav v-if="r.state === 'reviewing' && r.review">
          <button class="primary" @click="decide(r, 'accept')">核验上线</button
          ><button @click="decide(r, 'reject')">驳回</button>
        </nav>
        <nav v-if="r.state === 'live'">
          <a :href="'/w/' + r.slug" target="_blank">打开分享页 ↗</a
          ><button v-if="r.withdraw" @click="decide(r, 'withdraw')">
            撤回入口
          </button>
        </nav>
      </article>
    </template>
    <template v-if="tab === 1 && imports">
      <article class="panel" v-if="imports.publishers.length">
        <h2>导入华为脱敏报表</h2>
        <p>
          UTF-8 CSV · 账期按北京时间（UTC+8）计算 · 金额使用最小货币单位 · 最多 500 行<br /><code>{{
            imports.header
          }}</code>
        </p>
        <form @submit.prevent="upload">
          <select v-model="form.publisher" aria-label="发行主体">
            <option v-for="p in imports.publishers" :key="p">{{ p }}</option>
          </select>
          <input
            required
            type="month"
            v-model="form.period"
            aria-label="账期"
            placeholder="YYYY-MM"
          />
          <input
            required
            pattern="[A-Z]{3}"
            v-model="form.currency"
            aria-label="币种"
          />
          <select v-model="form.simulation" aria-label="账本">
            <option :value="true">模拟验算</option>
            <option :value="false">正式报表</option>
          </select>
          <input type="file" accept=".csv" @change="pick" required /><button
            class="primary"
            :disabled="busy || !form.csv"
          >
            导入预览
          </button>
        </form>
      </article>
      <p v-if="!imports.batches.length">
        暂无报表。指定华为发行人可导入，独立复核员逐行确认。
      </p>
      <select
        v-else
        aria-label="查看批次"
        :disabled="busy"
        :value="batch?.id || ''"
        @change="open(($event.target as HTMLSelectElement).value)"
      >
        <option value="" disabled>选择批次</option>
        <option v-for="b in imports.batches" :key="b.id" :value="b.id">
          {{ b.simulation ? "模拟" : "正式" }} · {{ b.publisher }} ·
          {{ b.period }} {{ b.currency }} · {{ b.id.slice(0, 8) }}
        </option>
      </select>
      <article v-if="batch" class="panel">
        <h2>
          {{ batch.simulation ? "模拟验算" : "正式报表" }} ·
          {{ batch.publisher }} · {{ batch.period }}
        </h2>
        <p>
          {{ batch.currency }} 最小单位 · 原始 {{ batch.total }} / 已入账
          {{ batch.posted }} / 重复或已排除 {{ batch.duplicates }} / 待核对
          {{ batch.pending }}
        </p>
        <small
          >原件 SHA-256 {{ batch.file_hash }}<br />解析 SHA-256
          {{ batch.digest }}</small
        >
        <section v-for="l in batch.lines" :key="l.id">
          <strong
            >#{{ l.number }} · {{ l.source || l.reference || "无来源编号" }} ·
            {{ l.net_minor }} · {{ l.status }}</strong
          >
          <div>
            {{ l.external_id }} / {{ l.region }} /
            {{ l.sold_at || "无销售时间" }} {{ l.version }} {{ l.reason }}
          </div>
          <small>{{ l.snapshot }}</small>
          <div v-if="l.posting">入账编号 {{ l.posting }} <span v-if="l.original"> · 冲销 {{ l.original }}</span></div>
          <div v-if="batch.review && !l.posting && l.status !== '已排除错报' && l.net_minor < 0 && l.status !== '已暂缓'">
            <input v-model.trim="l.original" placeholder="原销售入账编号（UUID）" />
            <select v-model="l.fee" aria-label="退款协议">
              <option :value="undefined" disabled>核实退款协议</option>
              <option value="yes">按协议退服务费</option>
              <option value="no">按协议不退服务费</option>
            </select>
          </div>
          <select v-if="batch.review && !l.posting && l.status !== '已排除错报' && l.net_minor > 0" v-model="l.category" aria-label="销售口径">
            <option :value="undefined">未知（不计销量）</option>
            <option value="order">已核实外部付费订单</option>
            <option value="aggregate">外部销量汇总</option>
            <option value="self">自购</option>
            <option value="internal">内部测试</option>
          </select>
          <nav v-if="batch.review && l.status !== '已排除错报' && l.status !== '已入账'">
            <button v-if="l.can_dismiss" :disabled="busy" @click="review(batch,l,false,false,true)">核实并排除错报</button>
            <button
              v-if="l.status === '来源已暂缓' && l.hold_batch"
              :disabled="busy"
              @click="open(l.hold_batch)"
            >
              查看原暂缓批次
            </button>
            <button
              v-else-if="l.status === '已暂缓'"
              :disabled="busy"
              @click="review(batch, l, false, true)"
            >
              恢复复核
            </button>
            <template v-else>
              <input
                v-if="!l.source"
                v-model="l.reference"
                placeholder="人工查重后的唯一编号"
              />
              <button
                :disabled="busy || (l.net_minor < 0 ? !l.original || !l.fee : !l.snapshot) || (!l.source && !l.reference)"
                @click="review(batch, l, true)"
              >
                {{ l.net_minor < 0 ? "确认冲销" : "确认入账" }}
              </button>
              <button :disabled="busy" @click="review(batch, l, false)">
                暂缓
              </button></template
            >
          </nav>
        </section>
      </article>
    </template>
    <Operations v-if="tab===3" :key="revision" />
    <template v-if="tab === 2">
      <label
        ><input
          type="checkbox"
          :disabled="busy"
          v-model="sim"
          @change="run(refresh)"
        />
        查看模拟账单</label
      >
      <p>
        {{ sim ? "模拟验算，不计入真实收益" : "已复核分配，付款进度见「结算与争议」" }} ·
        金额为最小货币单位
      </p>
      <p v-if="!bills.length && !busy">暂无相关明细。</p>
      <article class="panel" v-for="g in bills" :key="`${g.publisher}:${g.period}:${g.currency}`">
        <div class="row">
          <h2>{{ g.publisher }} · {{ g.period }}</h2>
          <strong>{{ g.currency }} {{ g.total }}</strong>
        </div>
        <section v-for="l in g.lines" :key="l.posting">
          <b>{{ l.name }} v{{ l.version }} · 我的份额 {{ l.amount }}</b>
          <div>
            渠道净额 {{ l.net }} − 服务费 {{ l.fee }} · 分配比例
            {{ l.bps / 100 }}%
          </div>
          <details>
            <summary>追溯来源</summary>
            入账 {{ l.posting }} <span v-if="l.original"> · 冲销 {{ l.original }}</span><br/>批次 {{ l.batch }} / 行 {{ l.source }}<br />快照 {{ l.snapshot
            }}<br />摘要 {{ l.digest }}
          </details>
        </section>
      </article>
    </template>
  </section>
</template>
<style scoped>
.desk {
  max-width: 920px;
  margin: auto;
  overflow-wrap: anywhere;
}
.desk nav,
form,
.row {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin: 16px 0;
}
.panel {
  margin: 16px 0;
  padding: 24px;
}
.panel section {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid #dce3ee;
}
.desk strong {
  color: #1559c5;
}
input,
select {
  max-width: 100%;
  min-width: 0;
}
form input {
  flex: 1 1 200px;
}
summary {
  color: #315a89;
}
small {
  display: block;
}
</style>
