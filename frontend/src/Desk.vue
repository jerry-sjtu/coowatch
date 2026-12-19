<script setup lang="ts">
import { computed, ref, onMounted, reactive } from "vue";
import Operations from "./Operations.vue";
import {
  api,
  importCsv,
  listImports,
  type FinanceTemplate,
  type ImportBatch,
  type ImportLine,
  type ImportPreview,
  type ImportsResponse,
} from "./api";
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
type Batch = ImportBatch;
type Line = ImportLine;
type Preview = ImportPreview;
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
const tabs = ["Release Review", "Channel Reconciliation", "My Statements", "Settlement & Disputes"];
const tab = ref(0),
  busy = ref(false),
  notice = ref(""),
  sim = ref(false);
const desk = ref<{ candidates: Candidate[]; submissions: Submission[] }>();
const imports = ref<ImportsResponse>();
const batch = ref<Preview>();
const bills = ref<Statement[]>([]);
const form = reactive({
  template: "huawei-v1" as FinanceTemplate,
  publisher: "",
  period: "",
  currency: "USD",
  simulation: true,
  csv: "",
});
const activeTemplate = computed(() => {
  const tpl = imports.value?.templates?.[form.template];
  if (tpl) return tpl;
  if (form.template === "huawei-v1" && imports.value) {
    return {
      header: imports.value.header,
      publishers: imports.value.publishers,
    };
  }
  return { header: "", publishers: [] };
});
const availableTemplates = computed(() => {
  const tpls = imports.value?.templates;
  if (tpls) return Object.keys(tpls) as FinanceTemplate[];
  return ["huawei-v1"] as FinanceTemplate[];
});
const hasAnyImportPublishers = computed(() => {
  if (imports.value?.templates) {
    return Object.values(imports.value.templates).some(
      (t) => t.publishers.length > 0,
    );
  }
  return Boolean(imports.value?.publishers.length);
});
function syncTemplatePublisher() {
  const pubs = activeTemplate.value.publishers;
  if (!pubs.includes(form.publisher)) {
    form.publisher = pubs[0] || "";
  }
}
const evidence = reactive<Record<string, string>>({}),
  external = reactive<Record<string, string>>({});
const starts = reactive<Record<string, string>>({}),
  ends = reactive<Record<string, string>>({});
const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
function timestamp(value?: string) {
  return value ? new Date(value).toISOString() : undefined;
}
function confirmPeriod(r: Submission) {
  const reason = prompt("Enter channel timestamp verification basis");
  if (reason?.trim())
    mutate("submissions/" + r.id + "/channel", {
      channel_start: r.channel_start ? undefined : timestamp(starts[r.id]),
      channel_end: timestamp(ends[r.id]),
      reason,
    });
}
const states: Record<string, string> = {
  reviewing: "Pending review",
  live: "Live",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
  replaced: "Previous version",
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
    imports.value = await listImports();
    if (imports.value.templates && !activeTemplate.value.publishers.length) {
      const firstWithPub = availableTemplates.value.find(
        (t) => (imports.value?.templates?.[t]?.publishers.length ?? 0) > 0,
      );
      if (firstWithPub) form.template = firstWithPub;
    }
    syncTemplatePublisher();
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
    notice.value = "Updated";
  });
}
function decide(r: Submission, action: string) {
  const reason = prompt(
    action === "withdraw"
      ? "Withdraw site listing; record reason and external takedown status"
      : action === "accept"
        ? "Confirm publisher eligibility, rights, package digest, privacy, and device test (Huawei live or Apple added in iPhone Safari). Enter verification basis"
        : "Enter rejection reason",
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
      if (file.size > 400000) throw Error("File too large; split the report");
      form.csv = new TextDecoder("utf-8", {
        fatal: true,
        ignoreBOM: true,
      }).decode(await file.arrayBuffer());
    });
}
function review(b: Preview, l: Line, accept: boolean, resume = false, dismiss = false) {
  const reason = prompt(
    dismiss ? "Dismiss only if original posting is valid and this line is misreported. Enter channel correction basis; raw report is preserved." : resume
      ? "Enter reason for resuming review"
      : accept
        ? "Verified original report and parsed digest; enter review basis"
        : "Enter hold reason",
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
    batch.value = await api<Preview>("imports/" + id);
  });
}
function upload() {
  run(async () => {
    batch.value = await importCsv(form);
    await refresh();
  });
}
onMounted(() => run(refresh));
</script>
<template>
  <section class="desk">
    <div class="row">
      <h1>Publishing &amp; Payouts</h1>
      <button :disabled="busy" @click="run(refresh)">Refresh</button>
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
    <p role="status" v-if="notice || busy">{{ busy ? "Processing…" : notice }}</p>
    <template v-if="tab === 0 && desk">
      <p>Only designated publishers who signed off may submit. Existing listing stays active until approved.</p>
      <article class="panel" v-for="c in desk.candidates" :key="c.snapshot">
        <h2>{{ c.name }} · {{ c.platform }} v{{ c.version }}</h2>
        <p>{{ c.publisher }} / {{ c.region }} · Co-signed</p>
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
              c.platform === 'apple'
                ? 'Config registration ID'
                : c.platform === 'garmin'
                  ? 'Connect IQ App UUID'
                  : 'Huawei channel item ID'
            "
          />
          <input
            required
            maxlength="500"
            v-model="evidence[c.snapshot]"
            :placeholder="
              c.platform === 'garmin'
                ? 'Connect IQ Store receipt or submission URL'
                : 'Release receipt or Safari test evidence ID'
            "
          />
          <button class="primary" :disabled="busy">
            {{ c.relist_of ? "Resubmit under Original Terms" : "Submit for Verification" }}
          </button>
        </form>
      </article>
      <p v-if="!desk.candidates.length && !desk.submissions.length">
        No candidates or review submissions yet.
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
          <summary>Verify Digests</summary>
          Sign-off {{ r.digest }}<br />Package {{ r.artifact }}
        </details>
        <template v-if="(r.platform === 'huawei' || r.platform === 'garmin') && r.state !== 'rejected'">
          <p v-if="r.channel_start">
            Channel active {{ new Date(r.channel_start).toLocaleString() }} ·
            {{
              r.channel_end
                ? new Date(r.channel_end).toLocaleString()
                : r.state === "live"
                  ? "Active"
                  : "End time pending verification"
            }}
            {{ localZone }}<br />{{ r.channel_proof }}
          </p>
          <div
            v-if="
              r.review &&
              (!r.channel_start || (r.state !== 'live' && !r.channel_end))
            "
          >
            <small>Enter channel receipt timestamps in {{ localZone }}</small>
            <label v-if="!r.channel_start"
              >Actual Start Time
              <input type="datetime-local" step="1" v-model="starts[r.id]"
            /></label>
            <label v-if="r.state !== 'live'"
              >{{
                r.state === "reviewing"
                  ? "Previous Release End Time (optional if seamless swap of same item)"
                  : "Actual End Time"
              }}
              <input type="datetime-local" step="1" v-model="ends[r.id]"
            /></label>
            <button
              v-if="r.state !== 'reviewing'"
              :disabled="busy"
              @click="confirmPeriod(r)"
            >
              Verify Channel Period
            </button>
          </div>
        </template>
        <nav v-if="r.state === 'reviewing' && r.review">
          <button class="primary" @click="decide(r, 'accept')">Approve &amp; Publish</button
          ><button @click="decide(r, 'reject')">Reject</button>
        </nav>
        <nav v-if="r.state === 'live'">
          <a :href="'/w/' + r.slug" target="_blank">Open Share Page ↗</a
          ><button v-if="r.withdraw" @click="decide(r, 'withdraw')">
            Withdraw Listing
          </button>
        </nav>
      </article>
    </template>
    <template v-if="tab === 1 && imports">
      <article class="panel" v-if="hasAnyImportPublishers">
        <div class="row">
          <h2>
            {{
              form.template === "garmin-v1"
                ? "Import Garmin Connect IQ Report"
                : "Import Huawei Redacted Report"
            }}
          </h2>
          <select
            v-model="form.template"
            @change="syncTemplatePublisher"
            aria-label="Import Template"
          >
            <option
              v-for="tpl in availableTemplates"
              :key="tpl"
              :value="tpl"
            >
              {{ tpl === "garmin-v1" ? "Garmin (garmin-v1)" : "Huawei (huawei-v1)" }}
            </option>
          </select>
        </div>
        <p>
          {{
            form.template === "garmin-v1"
              ? "UTF-8 CSV · Period in UTC · Amounts in minor currency units (net after 15% commission) · Max 500 rows"
              : "UTF-8 CSV · Period in Beijing Time (UTC+8) · Amounts in minor currency units · Max 500 rows"
          }}<br /><code>{{ activeTemplate.header }}</code>
        </p>
        <p v-if="!activeTemplate.publishers.length">
          No designated publisher identity for {{ form.template }}.
        </p>
        <form v-else @submit.prevent="upload">
          <select v-model="form.publisher" aria-label="Publisher">
            <option v-for="p in activeTemplate.publishers" :key="p">{{ p }}</option>
          </select>
          <input
            required
            type="month"
            v-model="form.period"
            aria-label="Period"
            placeholder="YYYY-MM"
          />
          <input
            required
            pattern="[A-Z]{3}"
            v-model="form.currency"
            aria-label="Currency"
          />
          <select v-model="form.simulation" aria-label="Ledger">
            <option :value="true">Simulation</option>
            <option :value="false">Official Report</option>
          </select>
          <input type="file" accept=".csv" @change="pick" required /><button
            class="primary"
            :disabled="busy || !form.csv"
          >
            Import Preview
          </button>
        </form>
      </article>
      <p v-if="!imports.batches.length">
        No reports yet. Designated Huawei or Garmin publishers can import CSVs for line-by-line independent review.
      </p>
      <select
        v-else
        aria-label="Select Batch"
        :disabled="busy"
        :value="batch?.id || ''"
        @change="open(($event.target as HTMLSelectElement).value)"
      >
        <option value="" disabled>Select batch</option>
        <option v-for="b in imports.batches" :key="b.id" :value="b.id">
          {{ b.simulation ? "Simulation" : "Official" }} ·
          {{ b.template || "huawei-v1" }} · {{ b.publisher }} · {{ b.period }}
          {{ b.currency }} · {{ b.id.slice(0, 8) }}
        </option>
      </select>
      <article v-if="batch" class="panel">
        <h2>
          {{ batch.simulation ? "Simulation" : "Official Report" }} ·
          {{ batch.template || "huawei-v1" }} · {{ batch.publisher }} ·
          {{ batch.period }}
        </h2>
        <p>
          {{ batch.currency }} minor units · Gross {{ batch.total }} / Posted
          {{ batch.posted }} / Duplicate or Dismissed {{ batch.duplicates }} / Pending
          {{ batch.pending }}
        </p>
        <small
          >Original SHA-256 {{ batch.file_hash }}<br />Parsed SHA-256
          {{ batch.digest }}</small
        >
        <section v-for="l in batch.lines" :key="l.id">
          <strong
            >#{{ l.number }} · {{ l.source || l.reference || "No source ID" }} ·
            {{ l.net_minor }} · {{ l.status }}</strong
          >
          <div v-if="l.gross_minor !== undefined && l.gross_minor !== null">
            Gross {{ l.gross_minor }} · Commission
            {{ l.commission_minor ?? l.gross_minor - l.net_minor }} · Net
            {{ l.net_minor }}
            <span v-if="l.refund_window_ends">
              · Refund window ends
              {{ new Date(l.refund_window_ends).toLocaleString() }}
            </span>
          </div>
          <div>
            {{ l.external_id }} / {{ l.region }} /
            {{ l.sold_at || "No sale timestamp" }} {{ l.version }} {{ l.reason }}
          </div>
          <small>{{ l.snapshot }}</small>
          <div v-if="l.posting">Posting ID {{ l.posting }} <span v-if="l.original"> · Reverses {{ l.original }}</span></div>
          <div v-if="batch.review && !l.posting && l.status !== 'Dismissed misreport' && l.net_minor < 0 && l.status !== 'On hold'">
            <input v-model.trim="l.original" placeholder="Original sale posting ID (UUID)" />
            <select v-model="l.fee" aria-label="Refund terms">
              <option :value="undefined" disabled>Verify refund terms</option>
              <option value="yes">Return service fee per agreement</option>
              <option value="no">Keep service fee per agreement</option>
            </select>
          </div>
          <select v-if="batch.review && !l.posting && l.status !== 'Dismissed misreport' && l.net_minor > 0" v-model="l.category" aria-label="Order category">
            <option :value="undefined">Unknown (excluded from order count)</option>
            <option value="order">Verified external paid order</option>
            <option value="aggregate">External sales aggregate</option>
            <option value="self">Self-purchase</option>
            <option value="internal">Internal test</option>
          </select>
          <nav v-if="batch.review && l.status !== 'Dismissed misreport' && l.status !== 'Posted'">
            <button v-if="l.can_dismiss" :disabled="busy" @click="review(batch,l,false,false,true)">Verify &amp; Dismiss Misreport</button>
            <button
              v-if="l.status === 'Source on hold' && l.hold_batch"
              :disabled="busy"
              @click="open(l.hold_batch)"
            >
              View Held Batch
            </button>
            <button
              v-else-if="l.status === 'On hold'"
              :disabled="busy"
              @click="review(batch, l, false, true)"
            >
              Resume Review
            </button>
            <template v-else>
              <input
                v-if="!l.source"
                v-model="l.reference"
                placeholder="Unique ID after manual check"
              />
              <button
                :disabled="busy || (l.net_minor < 0 ? !l.original || !l.fee : !l.snapshot) || (!l.source && !l.reference)"
                @click="review(batch, l, true)"
              >
                {{ l.net_minor < 0 ? "Confirm Reversal" : "Confirm & Post" }}
              </button>
              <button :disabled="busy" @click="review(batch, l, false)">
                Hold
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
        View simulation statements</label
      >
      <p>
        {{ sim ? "Simulation only; excluded from actual payouts" : "Reviewed allocations; see Settlement & Disputes for payout status" }} ·
        Amounts in minor currency units
      </p>
      <p v-if="!bills.length && !busy">No statements yet.</p>
      <article class="panel" v-for="g in bills" :key="`${g.publisher}:${g.period}:${g.currency}`">
        <div class="row">
          <h2>{{ g.publisher }} · {{ g.period }}</h2>
          <strong>{{ g.currency }} {{ g.total }}</strong>
        </div>
        <section v-for="l in g.lines" :key="l.posting">
          <b>{{ l.name }} v{{ l.version }} · My share {{ l.amount }}</b>
          <div>
            Channel net {{ l.net }} − Service fee {{ l.fee }} · Share
            {{ l.bps / 100 }}%
          </div>
          <details>
            <summary>Trace Source</summary>
            Posting {{ l.posting }} <span v-if="l.original"> · Reverses {{ l.original }}</span><br/>Batch {{ l.batch }} / Line {{ l.source }}<br />Snapshot {{ l.snapshot
            }}<br />Digest {{ l.digest }}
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
