<script setup lang="ts">
import { ref, onMounted, computed } from "vue";
import { api } from "./api";
type Profile = {
  id: string;
  platform: string;
  device: string;
  os: string;
  phone: string;
  region: string;
  base: string;
  dependencies: string;
  version: string;
  authors: string[];
  currency: string;
  price_minor: number;
};
type Work = {
  name: string;
  profiles: Profile[];
  selected?: string;
  url?: string;
  search?: string;
  reason_code: string;
};
const path = "works/" + location.pathname.split("/").pop();
const work = ref<Work>(),
  choice = ref(""),
  message = ref(""),
  device = ref(""),
  notice = ref(""),
  busy = ref(false);
const current = computed(() =>
  work.value?.profiles.find((x) => x.id === work.value?.selected),
);
const iphone = /iPhone/.test(navigator.userAgent);
const visit = ref(""), started = ref(false), reported = ref(false);
async function observe(event: string) {
  const submission = current.value?.id;
  if (!submission) return;
  try {
    if (event==="detail") await api("me");
    const result = await api<{visit?:string}>(
      path+"/observe",
      {submission,event,visit:visit.value||undefined},
      undefined,
      undefined,
      "POST",
      event==="start"?{keepalive:true}:undefined,
    );
    if (current.value?.id!==submission) return;
    if (event==="detail") visit.value=result?.visit || "";
    else if(event==="start") started.value=true;
    else reported.value=true;
  } catch {
    if(event==="success" || event==="failure") notice.value="反馈未保存，请稍后重试。";
  }
}
async function load() {
  visit.value="";
  started.value=reported.value=false;
  busy.value = true;
  notice.value = "";
  try {
    const p = work.value?.profiles.find((x) => x.id === choice.value);
    const query = p
      ? new URLSearchParams({
          platform: p.platform,
          device: p.device,
          os: p.os,
          phone: p.phone,
          region: p.region,
        }).toString()
      : "";
    work.value = await api<Work>(path + "?" + query);
    choice.value = work.value.selected || "";
    device.value = current.value?.device || "";
    if(current.value) void observe("detail");
  } catch {
    work.value = undefined;
    notice.value = "暂时无法查看此作品，请稍后刷新。";
  } finally {
    busy.value = false;
  }
}
async function send() {
  try {
    await api("me");
    await api(path + "/feedback", {
      device: device.value,
      message: message.value,
    });
    message.value = "";
    notice.value = "反馈已收到，谢谢。";
  } catch {
    notice.value = "未能发送，请稍后重试。";
  }
}
onMounted(load);
</script>
<template>
  <header><a class="brand" href="/">Coowatch</a><small>表盘作品</small></header>
  <main class="work">
    <article v-if="work" class="login">
      <div class="visual">
        <img
          v-if="work.profiles.length"
          :src="
            '/api/v1/' +
            path +
            '/cover.png?id=' +
            (current || work.profiles[0]).id
          "
          alt="表盘模拟预览"
        /><small>{{
          work.profiles.length ? "模拟预览 · 实际显示以手表为准" : "暂未上架"
        }}</small>
      </div>
      <section class="signin">
        <span class="eyebrow">COOWATCH / COLLECTION</span>
        <h1>{{ work.name }}</h1>
        <template v-if="work.profiles.length">
          <p>请选择与你的设备、系统和地区一致的实测组合。</p>
          <select
            aria-label="实测设备"
            v-model="choice"
            @change="load"
            :disabled="busy"
          >
            <option value="">选择实测设备</option>
            <option v-for="p in work.profiles" :key="p.id" :value="p.id">
              {{ p.platform === "apple" ? "Apple" : "华为" }} · {{ p.device }} ·
              {{ p.os }} {{ p.phone }} · {{ p.region }}
            </option>
          </select>
          <p v-if="work.reason_code === 'UNTESTED'">
            实测范围有变化，请重新选择。
          </p>
          <div v-if="current && !busy">
            <p>v{{ current.version }} · {{ current.authors.join(" / ") }}</p>
            <template v-if="work.url"
              ><p>
                免费配置 · {{ current.base }}<br />依赖与费用说明
                {{ current.dependencies }}
              </p>
              <a v-if="iphone" class="add" @click="observe('start')" :href="work.url"
                >添加到 Apple Watch</a
              >
              <div v-else>
                <img
                  width="144"
                  :src="'/api/v1/' + path + '/qr.png'"
                  alt="使用 iPhone 扫码打开此页"
                />
                <p>使用 iPhone 扫码，在 Safari 中打开并选择实测设备。</p>
              </div>
              <small
                >请先安装所需应用，确认手表已配对。下载后按系统提示添加。</small
              >
            </template>
            <template v-if="work.search"
              ><h3>在华为官方表盘市场搜索「{{ work.search }}」</h3>
              <button v-if="visit && !started" @click="observe('start')">我开始去官方市场搜索</button>
              <p>
                华为运动健康 → 设备 → 表盘市场。{{
                  current.price_minor ? "价格以官方页面为准" : "免费"
                }}，请核对名称与兼容性。
              </p></template
            >
            <div v-if="started && !reported">
              是否已成功安装？
              <button @click="observe('success')">已安装</button>
              <button @click="observe('failure')">未成功</button>
            </div>
            <small v-if="reported">已记录安装反馈，谢谢。</small>
          </div></template
        >
        <p v-else>
          当前没有可用版本。华为已购用户请通过原购买渠道查询订单或联系客服。Apple
          用户请在 iPhone 的 Watch 应用中检查已添加的表盘。
        </p>
        <details>
          <summary>没有我的设备，或安装遇到问题</summary>
          <form @submit.prevent="send">
            <input
              required
              maxlength="100"
              v-model="device"
              placeholder="设备型号及系统"
            /><textarea
              required
              maxlength="500"
              v-model="message"
              placeholder="适配需求或问题描述，请勿填写个人信息"
            ></textarea
            ><button>提交反馈</button>
          </form>
        </details>
      </section>
    </article>
    <p role="status">{{ notice }}</p>
  </main>
</template>
<style scoped>
.work {
  max-width: 960px;
  overflow-wrap: anywhere;
}
.visual {
  display: grid;
  place-items: center;
  background: linear-gradient(145deg, #dce9fa, #f0f5fd);
  align-self: stretch;
  padding: 12%;
  gap: 16px;
  align-content: center;
}
.visual img {
  width: 85%;
  filter: drop-shadow(0 18px 24px #12335633);
}
.signin {
  min-width: 0;
}
select,
input,
textarea {
  width: 100%;
  margin: 6px 0;
}
.add {
  display: block;
  padding: 14px;
  background: black;
  color: white;
  text-align: center;
  text-decoration: none;
  border-radius: 14px;
  margin: 14px 0;
}
details {
  margin-top: 22px;
  border-top: 1px solid #dde5ee;
  padding-top: 16px;
}
@media (max-width: 760px) {
  .login {
    grid-template-columns: 1fr;
    margin: 12px 0;
  }
  .visual {
    padding: 22px;
  }
  .visual img {
    max-width: 190px;
  }
  .signin {
    padding: 7%;
  }
}
</style>
