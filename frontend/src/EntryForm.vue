<script setup lang="ts">
import { ref, onMounted } from "vue";
import { api, upload, type Platform, type Release, type Project } from "./api";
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
onMounted(() => dialog.value?.showModal());
async function save(event: Event) {
  const fd = new FormData(event.currentTarget as HTMLFormElement);
  const file = fd.get("file") as File;
  fd.delete("file");
  const data = Object.fromEntries(fd);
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
    let path = "releases";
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
    } else {
      path += "/" + props.release!.id;
      if (props.mode === "test") {
        path += "/tests";
        data.photo = cached.id;
        data.tested_at = new Date(String(data.tested_at)).toISOString();
      } else {
        path += "/trials";
        data.evidence = cached.id;
      }
    }
    progress.value = "Saving…";
    const next = JSON.stringify(data);
    if (last && last !== next) requestKey = crypto.randomUUID();
    last = next;
    await api(path, data, requestKey);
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
                ? "Log Device Test"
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
            <label
              >Watch Model<input name="device" required maxlength="100"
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
        {{ progress || "Save Entry" }}
      </button>
    </form>
  </dialog>
</template>
