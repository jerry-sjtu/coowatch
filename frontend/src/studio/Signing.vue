<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, type Release } from "../api";
import { art, waitJob, type Job, type Studio, type Version } from "./types";
import Face from "./Face.vue";
const props = defineProps<{
  data: Studio;
  head?: Version;
  owner: boolean;
  user: string;
  release?: Release;
  synced: boolean;
}>();
const emit = defineEmits<{ refresh: []; packages: [] }>();
const test = computed(() => props.release?.tests.at(-1));
const snap = computed(() => props.data.snapshot);
const latest = computed(() => props.release);
const apple = computed(() => latest.value?.platform === "apple");
const huawei = computed(() => latest.value?.platform === "huawei");
const terms = ref({
  price_minor: 0,
  currency: "USD",
  region: "US",
  publisher: "",
});
watch(
  () => props.release,
  (r, old) => {
    if (!r) return;
    const changed = r.id !== old?.id;
    const platformManaged = r.platform === "wearos" || r.platform === "garmin";
    if (changed || !terms.value.region)
      terms.value.region = r.region || (platformManaged ? "GLOBAL" : "US");
    if (changed || !terms.value.publisher)
      terms.value.publisher =
        r.publisher || (platformManaged ? "Coowatch" : "");
    if (apple.value) terms.value.price_minor = 0;
  },
  { immediate: true },
);
const confirmed = ref(""),
  reason = ref(""),
  fee = ref(0),
  agreement = ref("");
const shares = ref<Record<string, number>>({});
watch(
  () => props.data.members,
  (members) => {
    shares.value = Object.fromEntries(
      members.map((m) => [m.id, shares.value[m.id] ?? 0]),
    );
  },
  { immediate: true, deep: true },
);
const total = computed(() =>
  Object.values(shares.value).reduce((a, b) => a + Number(b), 0),
);
const checked = ref<Job>(),
  busy = ref(false),
  error = ref(""),
  signature = ref("");
const previous = ref("");
const current = computed(() =>
  JSON.stringify([
    terms.value,
    props.release?.id,
    test.value?.id,
    props.head?.id,
  ]),
);
async function act(action: () => Promise<void>) {
  if (busy.value) return;
  error.value = "";
  busy.value = true;
  try {
    await action();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function inspect() {
  if (!latest.value || !props.head) return;
  const releaseId = latest.value.id,
    revision = props.head.id;
  void act(async () => {
    checked.value = undefined;
    previous.value = current.value;
    const task = await api<Job>("releases/" + releaseId + "/preflight", {
      revision,
      ...terms.value,
    });
    const job = await waitJob(task);
    if (job.state !== "done")
      throw new Error("Preflight did not complete; check the worker and retry");
    checked.value = job;
  });
}
function freeze() {
  if (!latest.value || !checked.value) return;
  const releaseId = latest.value.id,
    jobId = checked.value.id;
  void act(async () => {
    await api("releases/" + releaseId + "/snapshots", {
      job: jobId,
      shares: shares.value,
      fee_bps: fee.value,
      agreement: agreement.value,
      differences: confirmed.value,
      warning_reason: reason.value,
    });
    checked.value = undefined;
    signature.value = "";
    emit("refresh");
  });
}
function approve() {
  void act(async () => {
    const item = snap.value!;
    await api("snapshots/" + item.id + "/approve", { digest: item.digest });
    signature.value = "";
    emit("refresh");
  });
}
</script>
<template>
  <div class="sign">
    <div class="box">
      <div class="row">
        <h3>Release Candidate</h3>
        <button @click="emit('packages')">Packages &amp; Tests</button>
      </div>
      <p v-if="!head">Save a mainline version first.</p>
      <p v-else-if="!release || release.revision !== head.id">
        Register a package matching the current mainline first.
      </p>
      <template v-else>
        <p>
          {{ release.name }} · {{ release.version }} ·
          {{ test?.device || "Awaiting test" }} {{ test?.watch_os }}
        </p>
        <div class="pair compare">
          <div>
            <Face :design="head.cff" /><small>Simulated · v{{ head.seq }}</small>
          </div>
          <div>
            <img v-if="test" :src="art(test.photo)" alt="Device photo" /><small
              >Device · {{ test?.result === "pass" ? "Passed" : "Unverified" }}</small
            >
          </div>
        </div>
        <p>{{ test?.notes }}</p>
        <code>SHA-256 {{ release.digest }}</code>
        <template v-if="owner">
          <form @submit.prevent="inspect">
            <div class="pair">
              <label
                >Publisher<input
                  v-model="terms.publisher"
                  required
                  :readonly="huawei"
                  maxlength="100"
              /></label>
              <label
                >Region<input
                  v-model="terms.region"
                  :readonly="huawei"
                  maxlength="64"
                  required
              /></label>
              <label
                >Price (minor units)<input
                  type="number"
                  min="0"
                  v-model.number="terms.price_minor"
                  :readonly="apple"
                  required
              /></label>
              <label
                >Currency<input
                  v-model="terms.currency"
                  pattern="[A-Z]{3}"
                  maxlength="3"
                  required
              /></label>
            </div>
            <button class="primary" :disabled="busy || !synced">
              {{ busy ? "Processing…" : "Run Preflight" }}
            </button>
          </form>
          <form @submit.prevent="freeze" v-if="checked && previous === current">
            <div v-if="checked.result.diagnostics" class="panel">
              <small
                v-if="
                  typeof checked.result.diagnostics.aod_on_pixel_ratio ===
                  'number'
                "
              >
                AOD On-Pixel Ratio ·
                {{
                  (checked.result.diagnostics.aod_on_pixel_ratio * 100).toFixed(
                    1,
                  )
                }}%
              </small>
              <details
                v-if="
                  checked.result.diagnostics.devices &&
                  Object.keys(checked.result.diagnostics.devices).length
                "
                open
              >
                <summary>Per-Device Memory Breakdown</summary>
                <small
                  v-for="(dev, devId) in checked.result.diagnostics.devices"
                  :key="devId"
                >
                  {{ devId }} · {{ dev.bucket }} ·
                  {{ Math.round(dev.estimated_bytes / 1024) }} /
                  {{ Math.round(dev.limit_bytes / 1024) }} KB ({{
                    (dev.ratio * 100).toFixed(1)
                  }}%, {{ dev.status }})
                </small>
              </details>
            </div>
            <p v-for="b in checked.result.blocks" :key="b" role="alert">
              {{ b }}
            </p>
            <template v-if="!checked.result.blocks?.length">
              <h3>Preflight Passed · Sign-off &amp; Shares</h3>
              <label v-if="checked.result.warnings?.length"
                >{{ checked.result.warnings.join(", ")
                }}<input v-model="reason" placeholder="Reason for bypassing warnings" required
              /></label>
              <label
                >Package vs. Mainline &amp; Test Differences<textarea
                  v-model="confirmed"
                  required
                  placeholder="Describe any differences after checking files and device photos, or enter None"
                ></textarea>
              </label>
              <p>All members must confirm, including 0% contributors. 100 bps = 1%.</p>
              <label v-for="m in data.members" :key="m.id"
                >{{ m.name }} · {{ m.id.slice(0, 8)
                }}<input
                  type="number"
                  min="0"
                  max="10000"
                  v-model.number="shares[m.id]"
                  required
              /></label>
              <small
                >Total {{ total }} /
                {{ terms.price_minor ? 10000 : 0 }} bps</small
              >
              <label
                >Platform Fee (bps)<input
                  type="number"
                  v-model.number="fee"
                  min="0"
                  max="10000"
              /></label>
              <label v-if="fee"
                >Agreement &amp; Payout Basis<input v-model="agreement" required
              /></label>
              <button
                :disabled="
                  busy || !synced || total !== (terms.price_minor ? 10000 : 0)
                "
                class="primary"
              >
                {{ snap ? "Update Terms &amp; Re-initiate Sign-off" : "Initiate Joint Sign-off" }}
              </button>
            </template>
          </form>
        </template>
      </template>
    </div>
    <article class="box">
      <h3>
        {{
          !snap
            ? "Awaiting Sign-off"
            : snap.state === "ready"
              ? "All Confirmed · Ready to Submit"
              : "Joint Sign-off"
        }}
      </h3>
      <p role="alert" v-if="error">{{ error }}</p>
      <template v-if="snap">
        <h3>{{ snap.document.name }} · {{ snap.document.version }}</h3>
        <p>
          {{ snap.document.publisher }} · {{ snap.document.region }} ·
          {{ snap.document.price_minor }}
          {{ snap.document.currency }} (minor units)
        </p>
        <p>
          Service fee {{ snap.document.fee_bps / 100 }}%
          {{ snap.document.agreement }}
        </p>
        <p>
          Tested {{ snap.document.device }} {{ snap.document.watch_os }}
          {{ snap.document.phone_os }} {{ snap.document.base }}
          {{ snap.document.dependencies }}
        </p>
        <p>
          {{ snap.document.differences }} {{ snap.document.warning_reason }}
        </p>
        <p v-for="a in snap.document.assets" :key="a.layer">
          {{ a.layer }} · {{ a.proof }} · {{ a.region }} ·
          {{ a.commercial ? "Commercial" : "Non-commercial" }}
        </p>
        <div class="row remark" v-for="a in snap.document.authors" :key="a.id">
          <b>{{ a.name }} {{ a.id === user ? "(You)" : "" }}</b
          ><span
            >{{ a.bps / 100 }}% ·
            {{ snap.signed.includes(a.id) ? "Confirmed" : "Pending" }}</span
          >
        </div>
        <details>
          <summary>View Full Frozen Terms</summary>
          <pre>{{ JSON.stringify(snap.document, null, 2) }}</pre>
        </details>
        <code>Sign-off Digest {{ snap.digest }}</code>
        <template
          v-if="
            !snap.signed.includes(user) &&
            snap.document.authors.some((a) => a.id === user)
          "
        >
          <label class="check"
            ><input
              type="checkbox"
              :checked="signature === snap.digest"
              @change="signature = signature === snap.digest ? '' : snap.digest"
            />I have verified the rights, attribution, and revenue split for this version</label
          >
          <button
            class="primary"
            :disabled="signature !== snap.digest || busy || !synced"
            @click="approve"
          >
            Confirm My Sign-off
          </button>
        </template>
      </template>
      <p v-else>
        The owner initiates sign-off after reviewing the package and device photos. Replacing the package or editing mainline invalidates prior sign-offs.
      </p>
    </article>
  </div>
</template>
