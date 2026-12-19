<script setup lang="ts">
import { computed, ref, onMounted } from "vue";
import {
  api,
  getCompilerDevices,
  recordBatchDeviceTests,
  upload,
  type Platform,
  type Release,
  type Project,
} from "./api";

const props = defineProps<{
  project: Project;
  platform: Platform;
  release?: Release;
  head?: { id: string; seq: number };
  mode: "register" | "test" | "trial";
}>();
const emit = defineEmits<{ close: []; saved: [] }>();
const dialog = ref<HTMLDialogElement>();
const progress = ref(""),
  error = ref("");
const apple = props.platform === "apple";
const wearos = props.platform === "wearos";
const garmin = props.platform === "garmin";
const isPackage = props.mode === "register";
const key = crypto.randomUUID();
const binding = props.head;
let cached: { file: File; id: string } | undefined;
let last = "",
  requestKey = key;
const date = new Date();
const localTime = new Date(date.getTime() - date.getTimezoneOffset() * 60000)
  .toISOString()
  .slice(0, 23);

const PLATFORM_PRESET_DEVICES: Record<Platform, { id: string; label: string }[]> = {
  wearos: [
    { id: "Pixel Watch 3", label: "Pixel Watch 3 (Wear OS)" },
    { id: "Pixel Watch 2", label: "Pixel Watch 2 (Wear OS)" },
    { id: "Galaxy Watch 7", label: "Galaxy Watch 7 (Wear OS)" },
    { id: "OnePlus Watch 2", label: "OnePlus Watch 2 (Wear OS)" },
  ],
  garmin: [
    { id: "fenix847mm", label: "fenix847mm (AMOLED 454)" },
    { id: "epix2pro47mm", label: "epix2pro47mm (AMOLED 454)" },
    { id: "venu3", label: "venu3 (AMOLED 454)" },
    { id: "fr965", label: "fr965 (AMOLED 454)" },
    { id: "fenix7x", label: "fenix7x (MIP 280)" },
    { id: "fenix7", label: "fenix7 (MIP 260)" },
    { id: "fr955", label: "fr955 (MIP 260)" },
    { id: "fr255", label: "fr255 (MIP 260 Low-Mem)" },
    { id: "fenix7s", label: "fenix7s (MIP 240)" },
    { id: "fr55", label: "fr55 (MIP 208 Low-Mem)" },
  ],
  huawei: [
    { id: "Huawei Watch GT 4", label: "Huawei Watch GT 4" },
    { id: "Huawei Watch 4 Pro", label: "Huawei Watch 4 Pro" },
    { id: "Huawei Watch Fit 3", label: "Huawei Watch Fit 3" },
  ],
  apple: [
    { id: "Apple Watch Series 10", label: "Apple Watch Series 10" },
    { id: "Apple Watch Ultra 2", label: "Apple Watch Ultra 2" },
    { id: "Apple Watch SE", label: "Apple Watch SE" },
  ],
};

const deviceChoices = ref<{ id: string; label: string }[]>([
  ...PLATFORM_PRESET_DEVICES[props.platform],
]);
const selectedDevices = ref<string[]>([]);
const customDevice = ref("");
const singleDevice = ref("");

const isBatch = computed(() => selectedDevices.value.length > 1);

function toggleBatchDevice(deviceId: string, checked: boolean) {
  if (checked) {
    if (!selectedDevices.value.includes(deviceId) && selectedDevices.value.length < 20) {
      selectedDevices.value = [...selectedDevices.value, deviceId];
    }
  } else {
    selectedDevices.value = selectedDevices.value.filter((d) => d !== deviceId);
  }
}

function addCustomDevice() {
  const name = customDevice.value.trim();
  if (!name || name.length > 100) return;
  if (!deviceChoices.value.some((d) => d.id === name)) {
    deviceChoices.value = [...deviceChoices.value, { id: name, label: name }];
  }
  toggleBatchDevice(name, true);
  customDevice.value = "";
}

onMounted(async () => {
  dialog.value?.showModal();
  if (props.mode === "test" && garmin) {
    try {
      const res = await getCompilerDevices();
      const entries = Object.entries(res.garmin_devices || {});
      if (entries.length) {
        deviceChoices.value = entries.map(([id, info]) => ({
          id,
          label: `${id} (${(info.screen_type || "amoled").toUpperCase()} ${info.width}×${info.height})`,
        }));
      }
    } catch {
      // Fall back to static presets when compiler endpoint is unavailable.
    }
  }
});

async function save(event: Event) {
  const fd = new FormData(event.currentTarget as HTMLFormElement);
  const file = fd.get("file") as File;
  fd.delete("file");
  const data = Object.fromEntries(fd) as Record<string, unknown>;
  error.value = "";
  try {
    if (cached?.file !== file) {
      const id = await upload(
        file,
        props.project.id,
        isPackage ? props.platform : "photo",
        (s) => (progress.value = s),
      );
      cached = { file, id };
    }
    if (isPackage) {
      if (wearos || garmin) {
        if (!String(data.publisher || "").trim()) data.publisher = "Coowatch";
        if (!String(data.region || "").trim()) data.region = "GLOBAL";
      }
      Object.assign(data, {
        project: props.project.id,
        platform: props.platform,
        artifact: cached.id,
        revision: binding?.id ?? null,
      });
      progress.value = "Saving…";
      const next = JSON.stringify(data);
      if (last && last !== next) requestKey = crypto.randomUUID();
      last = next;
      await api("releases", data, requestKey);
      emit("saved");
      return;
    }

    if (props.mode === "test") {
      const testedAtIso = new Date(String(data.tested_at)).toISOString();
      if (selectedDevices.value.length > 1) {
        const batchPayload = {
          photo: cached.id,
          watch_os: String(data.watch_os || ""),
          ...(data.phone_os ? { phone_os: String(data.phone_os) } : {}),
          result: String(data.result || ""),
          notes: String(data.notes || ""),
          tested_at: testedAtIso,
          devices: selectedDevices.value,
        };
        progress.value = "Saving batch…";
        const next = JSON.stringify({ batch: true, ...batchPayload });
        if (last && last !== next) requestKey = crypto.randomUUID();
        last = next;
        await recordBatchDeviceTests(props.release!.id, batchPayload, requestKey);
        emit("saved");
        return;
      }

      const resolvedDevice =
        selectedDevices.value[0] || String(data.device || singleDevice.value || "").trim();
      if (!resolvedDevice) {
        throw new Error("Enter a watch model or select device(s) for testing");
      }
      data.device = resolvedDevice;
      data.photo = cached.id;
      data.tested_at = testedAtIso;
      progress.value = "Saving…";
      const next = JSON.stringify(data);
      if (last && last !== next) requestKey = crypto.randomUUID();
      last = next;
      await api("releases/" + props.release!.id + "/tests", data, requestKey);
      emit("saved");
      return;
    }

    data.evidence = cached.id;
    progress.value = "Saving…";
    const next = JSON.stringify(data);
    if (last && last !== next) requestKey = crypto.randomUUID();
    last = next;
    await api("releases/" + props.release!.id + "/trials", data, requestKey);
    emit("saved");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    progress.value = "";
  }
}
</script>
<template>
  <dialog ref="dialog" @cancel.prevent="!progress && emit('close')">
    <form @submit.prevent="save">
      <div class="row">
        <h2>
          {{
            isPackage
              ? "Register Package"
              : mode === "test"
                ? isBatch
                  ? `Log Batch Device Tests (${selectedDevices.length})`
                  : "Log Device Test"
                : "Log Huawei Trial Submission"
          }}
        </h2>
        <button
          class="plain"
          type="button"
          aria-label="Close"
          :disabled="!!progress"
          @click="emit('close')"
        >
          ✕
        </button>
      </div>
      <p>
        {{
          apple
            ? "Apple Watch"
            : wearos
              ? "Wear OS"
              : garmin
                ? "Garmin"
                : "Huawei Watch"
        }} ·
        {{ release ? release.name + " / " + release.version : project.name }}
      </p>
      <fieldset :disabled="!!progress">
        <template v-if="isPackage">
          <p>
            {{
              binding
                ? "Will bind to mainline v" + binding.seq + ". Confirm this package matches that version."
                : "No mainline version yet; this registration is record-only and cannot be used for sign-off."
            }}
          </p>
          <label
            >Watch Face Name<input
              name="name"
              :value="project.name"
              maxlength="100"
              required
          /></label>
          <label
            >Version<input
              name="version"
              placeholder="e.g. 1.0.0"
              maxlength="40"
              required
          /></label>
          <template v-if="apple">
            <label
              >Base Face<input name="base" required maxlength="100"
            /></label>
            <label
              >Required Apps &amp; Cost<input
                name="dependencies"
                placeholder='Enter "None" if no dependencies'
                required
                maxlength="300"
            /></label>
          </template>
          <template v-else-if="wearos || garmin">
            <label
              >Publisher<input
                name="publisher"
                value="Coowatch"
                placeholder="Coowatch"
                maxlength="100"
            /></label>
            <label
              >Region<input
                name="region"
                value="GLOBAL"
                placeholder="GLOBAL"
                maxlength="64"
            /></label>
          </template>
          <template v-else>
            <label
              >Publisher<input name="publisher" required maxlength="100"
            /></label>
            <label>Region<input name="region" required maxlength="64" /></label>
          </template>
          <label class="wide"
            >Package ·
            {{
              apple
                ? ".watchface"
                : wearos
                  ? ".apk / .aab"
                  : garmin
                    ? ".iq / .prg"
                    : ".hwt"
            }}, max 32 MB
            <input
              name="file"
              type="file"
              required
              :accept="
                apple
                  ? '.watchface'
                  : wearos
                    ? '.apk,.aab'
                    : garmin
                      ? '.iq,.prg'
                      : '.hwt'
              "
          /></label>
          <small class="wide"
            >Registered packages cannot be replaced. Use a new version number and re-test for updates.</small
          >
        </template>
        <template v-else>
          <template v-if="mode === 'test'">
            <div class="wide batch-devices">
              <div class="row">
                <strong>Multi-Device Batch Selection (Optional)</strong>
                <small>{{ selectedDevices.length }} / 20 selected</small>
              </div>
              <div class="chips">
                <label
                  v-for="dev in deviceChoices"
                  :key="dev.id"
                  class="check"
                >
                  <input
                    type="checkbox"
                    :checked="selectedDevices.includes(dev.id)"
                    :disabled="
                      !selectedDevices.includes(dev.id) &&
                      selectedDevices.length >= 20
                    "
                    @change="
                      toggleBatchDevice(
                        dev.id,
                        ($event.target as HTMLInputElement).checked,
                      )
                    "
                  />
                  {{ dev.label }}
                </label>
              </div>
              <div class="row">
                <input
                  v-model="customDevice"
                  maxlength="100"
                  placeholder="Add custom watch model (e.g. Moto Watch)"
                  @keydown.enter.prevent="addCustomDevice"
                />
                <button
                  type="button"
                  :disabled="!customDevice.trim() || selectedDevices.length >= 20"
                  @click="addCustomDevice"
                >
                  + Add Device
                </button>
              </div>
              <small v-if="isBatch">
                Batch mode active: {{ selectedDevices.length }} devices will be logged
                together under a shared batch ID.
              </small>
            </div>
            <label v-if="!selectedDevices.length"
              >Watch Model<input
                name="device"
                v-model="singleDevice"
                required
                maxlength="100"
            /></label>
            <label
              >Watch OS<input name="watch_os" required maxlength="80"
            /></label>
            <label v-if="apple"
              >iPhone OS<input name="phone_os" required maxlength="80"
            /></label>
            <label
              >Test Time<input
                name="tested_at"
                type="datetime-local"
                step="0.001"
                required
                :value="localTime"
            /></label>
            <label
              >Test Result<select name="result" required>
                <option value="">Select</option>
                <option value="pass">
                  {{ apple ? "Added via Safari" : "Displayed properly" }}
                </option>
                <option value="fail">Failed</option>
                <option value="blocked">Blocked</option>
              </select></label
            >
            <label class="wide"
              >{{
                apple
                  ? "Safari installation flow, dependencies, and differences"
                  : "Time, date, bounds, and visual differences"
              }}<textarea name="notes" required maxlength="1500"></textarea>
            </label>
          </template>
          <template v-else>
            <label
              >Channel Status<select name="status" required>
                <option value="">Select</option>
                <option value="submitted">Submitted</option>
                <option value="accepted">Approved</option>
                <option value="rejected">Rejected</option>
                <option value="blocked">Blocked</option>
              </select></label
            >
            <label
              >Channel Receipt ID<input
                name="reference"
                placeholder="Leave blank if blocked"
                maxlength="120"
            /></label>
            <label class="wide"
              >Publisher Qualification &amp; Verification Result<input
                name="qualification"
                required
                maxlength="300"
            /></label>
            <label class="wide"
              >Report Sample &amp; Available Fields<textarea
                name="report_sample"
                required
                maxlength="300"
              ></textarea>
            </label>
          </template>
          <label class="wide"
            >{{ mode === "test" ? "Device Photo" : "Redacted Channel Proof" }} · JPG /
            PNG<input
              type="file"
              name="file"
              accept="image/jpeg,image/png"
              required
          /></label>
          <small class="wide">Redact personal details, account IDs, and sensitive info before uploading.</small>
        </template>
      </fieldset>
      <p v-if="error" role="alert">{{ error }}</p>
      <button class="primary" :disabled="!!progress">
        {{
          progress ||
          (mode === "test" && isBatch
            ? `Save ${selectedDevices.length} Device Tests`
            : "Save Entry")
        }}
      </button>
    </form>
  </dialog>
</template>
