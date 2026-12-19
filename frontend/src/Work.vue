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
  action?: string | null;
  url?: string;
  search?: string;
  app_uuid?: string;
  reason_code: string;
};
const platformNames: Record<string, string> = {
  apple: "Apple",
  huawei: "Huawei",
  garmin: "Garmin",
  wearos: "Wear OS",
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
    if(event==="success" || event==="failure") notice.value="Failed to save feedback; please try again.";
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
    notice.value = "Unable to load this watch face right now; please refresh later.";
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
    notice.value = "Feedback received. Thank you.";
  } catch {
    notice.value = "Unable to send; please try again later.";
  }
}
onMounted(load);
</script>
<template>
  <header><a class="brand" href="/">Coowatch</a><small>Watch Face</small></header>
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
          alt="Watch face simulated preview"
        /><small>{{
          work.profiles.length ? "Simulated preview · Actual display may vary on device" : "Not currently listed"
        }}</small>
      </div>
      <section class="signin">
        <span class="eyebrow">COOWATCH / COLLECTION</span>
        <h1>{{ work.name }}</h1>
        <template v-if="work.profiles.length">
          <p>Select the tested combination matching your device, OS, and region.</p>
          <select
            aria-label="Tested Device"
            v-model="choice"
            @change="load"
            :disabled="busy"
          >
            <option value="">Select tested device</option>
            <option v-for="p in work.profiles" :key="p.id" :value="p.id">
              {{ platformNames[p.platform] || p.platform }} · {{ p.device }} ·
              {{ p.os }} {{ p.phone }} · {{ p.region }}
            </option>
          </select>
          <p v-if="work.reason_code === 'UNTESTED'">
            Tested device coverage changed; please select again.
          </p>
          <div v-if="current && !busy">
            <p>v{{ current.version }} · {{ current.authors.join(" / ") }}</p>
            <template v-if="current.platform === 'apple' || work.action === 'ADD_APPLE'"
              ><p>
                Free configuration · {{ current.base }}<br />Dependencies &amp; cost:
                {{ current.dependencies }}
              </p>
              <a v-if="iphone" class="add" @click="observe('start')" :href="work.url"
                >Add to Apple Watch</a
              >
              <div v-else>
                <img
                  width="144"
                  :src="'/api/v1/' + path + '/qr.png'"
                  alt="Scan with iPhone to open this page"
                />
                <p>Scan with iPhone to open in Safari and select your tested device.</p>
              </div>
              <small
                >Install any required apps first and make sure your watch is paired. Follow the system prompt after downloading.</small
              >
            </template>
            <template
              v-else-if="
                current.platform === 'garmin' || work.action === 'OPEN_GARMIN'
              "
              ><h3>
                Open "{{ work.search || work.name }}" in Garmin Connect IQ Store
              </h3>
              <a
                v-if="work.url"
                class="add"
                target="_blank"
                rel="noopener"
                @click="observe('start')"
                :href="work.url"
                >Open in Connect IQ Store ↗</a
              >
              <button v-else-if="visit && !started" @click="observe('start')">
                I'm installing from Connect IQ Store
              </button>
              <p>
                Garmin Connect IQ Store{{
                  work.app_uuid ? " · App ID " + work.app_uuid : ""
                }}. {{
                  current.price_minor ? "See official store for pricing" : "Free"
                }}; check device compatibility.
              </p></template
            >
            <template v-else-if="work.search"
              ><h3>Search "{{ work.search }}" in Huawei Watch Face Store</h3>
              <button v-if="visit && !started" @click="observe('start')">I'm searching in the store</button>
              <p>
                Huawei Health → Devices → Watch Faces. {{
                  current.price_minor ? "See official store for pricing" : "Free"
                }}; check the title and device compatibility.
              </p></template
            >
            <div v-if="started && !reported">
              Did it install successfully?
              <button @click="observe('success')">Installed</button>
              <button @click="observe('failure')">Did not install</button>
            </div>
            <small v-if="reported">Installation feedback recorded. Thank you.</small>
          </div></template
        >
        <p v-else>
          No available version at this time. Huawei and Garmin buyers can check orders or support via the store; Apple users can check added faces in the iPhone Watch app.
        </p>
        <details>
          <summary>Device not listed, or installation issue?</summary>
          <form @submit.prevent="send">
            <input
              required
              maxlength="100"
              v-model="device"
              placeholder="Device model and OS version"
            /><textarea
              required
              maxlength="500"
              v-model="message"
              placeholder="Device request or issue details (do not include personal info)"
            ></textarea
            ><button>Submit Feedback</button>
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
