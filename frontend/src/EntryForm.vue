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
    if (isPackage)
      Object.assign(data, {
        project: props.project.id,
        platform: props.platform,
        artifact: cached.id,
        revision: binding?.id ?? null,
      });
    else {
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
    progress.value = "正在保存…";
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
              ? "登记终包"
              : mode === "test"
                ? "记录真机实测"
                : "登记华为试提交"
          }}
        </h2>
        <button
          class="plain"
          type="button"
          aria-label="关闭"
          :disabled="!!progress"
          @click="emit('close')"
        >
          ✕
        </button>
      </div>
      <p>
        {{ apple ? "Apple Watch" : "华为手表" }} ·
        {{ release ? release.name + " / " + release.version : project.name }}
      </p>
      <fieldset :disabled="!!progress">
        <template v-if="isPackage">
          <p>
            {{
              binding
                ? "将绑定主线 v" + binding.seq + "，请确认终包对应此版。"
                : "尚无主线，本次登记仅作记录，不能用于签署。"
            }}
          </p>
          <label
            >表盘名称<input
              name="name"
              :value="project.name"
              maxlength="100"
              required
          /></label>
          <label
            >版本号<input
              name="version"
              placeholder="例如 1.0.0"
              maxlength="40"
              required
          /></label>
          <template v-if="apple">
            <label
              >系统底版<input name="base" required maxlength="100"
            /></label>
            <label
              >依赖 App 与费用<input
                name="dependencies"
                placeholder="没有依赖请填写“无”"
                required
                maxlength="300"
            /></label>
          </template>
          <template v-else>
            <label
              >发行主体<input name="publisher" required maxlength="100"
            /></label>
            <label>地区<input name="region" required maxlength="64" /></label>
          </template>
          <label class="wide"
            >终包 · {{ apple ? ".watchface" : ".hwt" }}，最大 32 MB
            <input
              name="file"
              type="file"
              required
              :accept="apple ? '.watchface' : '.hwt'"
          /></label>
          <small class="wide"
            >终包登记后不可替换。改版请使用新版本号并重新实测。</small
          >
        </template>
        <template v-else>
          <template v-if="mode === 'test'">
            <label
              >手表型号<input name="device" required maxlength="100"
            /></label>
            <label
              >手表系统<input name="watch_os" required maxlength="80"
            /></label>
            <label v-if="apple"
              >iPhone 系统<input name="phone_os" required maxlength="80"
            /></label>
            <label
              >实测时间<input
                name="tested_at"
                type="datetime-local"
                step="0.001"
                required
                :value="localTime"
            /></label>
            <label
              >实测结果<select name="result" required>
                <option value="">请选择</option>
                <option value="pass">
                  {{ apple ? "Safari 添加成功" : "显示正常" }}
                </option>
                <option value="fail">未通过</option>
                <option value="blocked">受阻</option>
              </select></label
            >
            <label class="wide"
              >{{
                apple
                  ? "Safari 添加过程、依赖及差异"
                  : "时间、日期、边界及差异"
              }}<textarea name="notes" required maxlength="1500"></textarea>
            </label>
          </template>
          <template v-else>
            <label
              >渠道状态<select name="status" required>
                <option value="">请选择</option>
                <option value="submitted">已提交</option>
                <option value="accepted">已通过</option>
                <option value="rejected">已驳回</option>
                <option value="blocked">受阻</option>
              </select></label
            >
            <label
              >渠道回执编号<input
                name="reference"
                placeholder="受阻时可留空"
                maxlength="120"
            /></label>
            <label class="wide"
              >主体资质与核验结果<input
                name="qualification"
                required
                maxlength="300"
            /></label>
            <label class="wide"
              >报表取样情况与可用字段<textarea
                name="report_sample"
                required
                maxlength="300"
              ></textarea>
            </label>
          </template>
          <label class="wide"
            >{{ mode === "test" ? "真机实拍" : "脱敏渠道凭证" }} · JPG /
            PNG<input
              type="file"
              name="file"
              accept="image/jpeg,image/png"
              required
          /></label>
          <small class="wide">请先遮盖照片中的个人资料、账号和敏感信息。</small>
        </template>
      </fieldset>
      <p v-if="error" role="alert">{{ error }}</p>
      <button class="primary" :disabled="!!progress">
        {{ progress || "保存登记" }}
      </button>
    </form>
  </dialog>
</template>
