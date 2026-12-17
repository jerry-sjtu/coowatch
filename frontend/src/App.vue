<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, defineAsyncComponent } from "vue";
import {
  api,
  type Session,
  type Project,
  type Workspace,
  type Release,
  type Platform,
} from "./api";
import Dial from "./Dial.vue";
import EntryForm from "./EntryForm.vue";
const Desk = defineAsyncComponent(() => import("./Desk.vue"));
const desk = ref(false);
const Editor = defineAsyncComponent(() => import("./studio/Editor.vue"));
const editing = ref(true);
const seed = new URLSearchParams(location.hash.slice(1));
const invite = ref(
  seed.get("invite") || sessionStorage.getItem("invite") || "",
);
const preview = seed.get("preview");
const previewUrl = ref("");
if (invite.value) sessionStorage.setItem("invite", invite.value);
if (seed.has("invite")) history.replaceState(null, "", "/");
function clearInvite() {
  invite.value = "";
  sessionStorage.removeItem("invite");
}
async function join() {
  try {
    const result = await api<{ id: string }>("invites/accept", {
      token: invite.value,
    });
    clearInvite();
    sessionStorage.setItem("project", result.id);
    location.assign("/");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function createProject() {
  const name = prompt("请输入新表盘名称");
  if (!name?.trim()) return;
  try {
    const result = await api<{ id: string }>("projects", { name });
    sessionStorage.setItem("project", result.id);
    location.assign("/");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
const session = ref<Session>();
const project = ref<Project>();
const workspace = ref<Workspace>();
const platform = ref<Platform>("huawei");
const platforms: Platform[] = ["huawei", "apple"];
const names = { huawei: "华为手表", apple: "Apple Watch" };
const accounts: Record<string, string> = {
  google: "Google",
  apple: "Apple ID",
  github: "GitHub",
};
const messages: Record<string, string> = {
  invite: "该身份尚未获邀，请联系内测负责人。",
  cancel: "授权已取消。",
  denied: "授权未完成，请检查身份后重试。",
  bind: "新身份已绑定。",
  reauth: "请在验证已有身份后 5 分钟内完成操作。",
};
const status: Record<string, string> = {
  pass: "通过",
  fail: "未通过",
  blocked: "受阻",
  submitted: "已提交",
  accepted: "已通过",
  rejected: "已驳回",
};
const auth = new URLSearchParams(location.search).get("auth") || "";
const settings = ref(["reauth", "bind"].includes(auth));
const notice = ref(messages[auth] || "");
const error = ref("");
const releases = computed(
  () =>
    workspace.value?.releases.filter((r) => r.platform === platform.value) ??
    [],
);
const enabled = computed(() =>
  workspace.value?.enabled.includes(platform.value),
);
const form = ref<{ mode: "test" | "trial" | "register"; release?: Release }>();
const format = (value: string) =>
  new Date(value).toLocaleString("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
  });
const file = (id: string, apple = false) =>
  "/api/v1/assets/" + id + (apple ? "/face.watchface" : "/file");
async function reload(background = false) {
  if (!project.value) return;
  const id = project.value.id;
  sessionStorage.setItem("project", id);
  if (!background) workspace.value = undefined;
  error.value = "";
  try {
    const result = await api<Workspace>("projects/" + id);
    if (id === project.value.id) workspace.value = result;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
const paging = ref(false);
async function older(r?: Release, kind: "tests" | "trials" = "tests") {
  const w = workspace.value,
    p = platform.value;
  if (!w || paging.value) return;
  paging.value = true;
  try {
    if (!r) {
      const result = await api<Workspace>(
        "projects/" +
          project.value!.id +
          "?platform=" +
          p +
          "&before=" +
          w.next_releases[p],
      );
      w.releases.push(...result.releases);
      w.next_releases[p] = result.next_releases[p];
    } else {
      const key = kind === "tests" ? "next_tests" : "next_trials";
      const result = await api<
        | Pick<Release, "tests" | "next_tests">
        | Pick<Release, "trials" | "next_trials">
      >("releases/" + r.id + "/" + kind + "/page?before=" + r[key]);
      if ("tests" in result) {
        r.tests.unshift(...result.tests);
        r.next_tests = result.next_tests;
      } else {
        r.trials.unshift(...result.trials);
        r.next_trials = result.next_trials;
      }
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    paging.value = false;
  }
}
async function init() {
  try {
    if (auth) history.replaceState(null, "", "/");
    session.value = await api<Session>("me");
    if (preview) {
      const response = await fetch("/api/v1/preview", {
        method: "POST",
        headers: { "X-CSRFToken": session.value.csrf },
        body: new URLSearchParams({ token: preview }),
      });
      if (!response.ok) throw new Error("预览已失效或被撤回");
      const blob = await response.blob();
      if (previewUrl.value) URL.revokeObjectURL(previewUrl.value);
      previewUrl.value = URL.createObjectURL(blob);
      return;
    }
    project.value =
      session.value.user?.projects.find(
        (p) => p.id === sessionStorage.getItem("project"),
      ) ?? session.value.user?.projects[0];
    await reload();
    if (!enabled.value && workspace.value?.enabled.length)
      platform.value = workspace.value.enabled[0];
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function signout() {
  try {
    await api("logout", {});
    location.assign("/");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(init);
onUnmounted(() => {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value);
    previewUrl.value = "";
  }
});
</script>

<template>
  <header>
    <div class="brand">
      <svg viewBox="0 0 36 36" width="32" aria-hidden="true">
        <circle
          cx="18"
          cy="18"
          r="15"
          stroke="currentColor"
          stroke-width="4"
          fill="none"
        />
        <path
          d="M9 17l5 6 9-12M18 18l5 5 5-7"
          fill="none"
          stroke="currentColor"
          stroke-width="3.2"
          stroke-linejoin="round"
        /></svg
      >Coowatch
    </div>
    <nav v-if="session?.user">
      <button
        class="plain"
        @click="
          settings = false;
          desk = !desk;
        "
      >
        {{ desk ? "工作室" : "发行与收益" }}
      </button>
      <button
        class="plain"
        @click="
          desk = false;
          settings = !settings;
        "
      >
        {{
          settings ? "返回工作室" : session.user.name + " · 账号"
        }}</button><button @click="signout">退出</button>
    </nav>
    <small v-else>创作者内测</small>
  </header>
  <main :class="{ workspace: session?.user }">
    <section v-if="preview" class="panel" style="text-align: center">
      <h2>只读预览</h2>
      <img
        v-if="previewUrl"
        :src="previewUrl"
        style="max-width: 100%"
        alt="表盘预览"
      />
      <p v-if="error">{{ error }}</p>
      <a href="/">前往工作室</a>
    </section>
    <template v-else>
      <div class="panel" v-if="invite">
        <p>
          {{
            session?.user
              ? "已收到项目邀请，请确认加入。"
              : "请先用受邀账号登录，再确认加入。"
          }}
        </p>
        <button v-if="session?.user" class="primary" @click="join">
          接受邀请</button
        ><button @click="clearInvite">忽略</button>
      </div>
      <p v-if="error" role="alert">
        {{ error }} <button @click="init">重试</button>
      </p>
      <p v-if="notice" class="notice" role="status">
        {{ notice }} <button class="plain" @click="notice = ''">关闭</button>
      </p>
      <p v-if="!session && !error">正在打开工作室…</p>
      <section v-else-if="session && !session.user" class="login">
        <div class="art">
          <div class="orbit"></div>
          <Dial round />
          <div class="caption">
            <strong>潮汐</strong><span>TIDES &nbsp; / &nbsp; 01</span>
          </div>
        </div>
        <div class="signin">
          <div class="eyebrow">CREATOR STUDIO</div>
          <h1>登录表盘工作室</h1>
          <p>与搭档一起管理表盘版本，记录真机实测。</p>
          <form
            v-for="(name, p) in accounts"
            :key="p"
            :action="'/auth/' + p + '/start'"
            method="post"
          >
            <input
              type="hidden"
              name="csrfmiddlewaretoken"
              :value="session.csrf"
            />
            <button :disabled="!session.providers.includes(p)">
              <svg v-if="p === 'google'" viewBox="0 0 24 24">
                <path d="M22 12H12" stroke="#4285f4" stroke-width="4" />
                <circle
                  cx="12"
                  cy="12"
                  r="9"
                  fill="none"
                  stroke="#ea4335"
                  stroke-width="4"
                  stroke-dasharray="16 41"
                  transform="rotate(144 12 12)"
                />
                <circle
                  v-for="(c, i) in ['#4285f4', '#34a853', '#fbbc05', '#ea4335']"
                  :key="c"
                  cx="12"
                  cy="12"
                  r="9"
                  fill="none"
                  :stroke="c"
                  stroke-width="4"
                  :stroke-dasharray="['9 48', '14 43', '8 49', '19 38'][i]"
                  :transform="'rotate(' + [0, 54, 142, 189][i] + ' 12 12)'"
                />
              </svg>
              <svg v-else-if="p === 'apple'" viewBox="0 0 24 24">
                <path
                  d="M16 1c0 2.4-1.7 4.7-4.1 4.6C11.7 3.4 13.8 1.1 16 1ZM20.9 16.7c-.7 2.2-3 6.3-5.1 6.3-1.5 0-2.2-1-3.9-1s-2.6 1-4 1C5 23 1.5 16.4 2 11.6c.5-4 3.8-6.2 6.6-5.6 1.5.3 2.5 1 3.4 1 1.2 0 2.7-1.4 5-1 1.6.2 2.9 1 3.8 2.3-3.9 2.1-3.6 6.7.1 8.4Z"
                />
              </svg>
              <svg v-else viewBox="0 0 24 24">
                <path
                  d="M12 1a11 11 0 0 0-3.5 21.4c.5.1.7-.2.7-.5v-2c-3.1.7-3.8-1.3-3.8-1.3-.5-1.3-1.3-1.6-1.3-1.6-1-.7.1-.7.1-.7 1.1.1 1.7 1.1 1.7 1.1 1 1.7 2.6 1.2 3.3.9.1-.7.4-1.2.7-1.5-2.5-.3-5.1-1.2-5.1-5.5 0-1.2.4-2.2 1.1-3-.1-.3-.5-1.4.1-3 0 0 .9-.3 3.1 1.1a10.9 10.9 0 0 1 5.8 0C17 5 18 5.3 18 5.3c.6 1.6.2 2.7.1 3 .7.8 1.1 1.8 1.1 3 0 4.3-2.6 5.2-5.1 5.5.4.4.8 1.1.8 2.2v2.9c0 .3.2.6.7.5A11 11 0 0 0 12 1Z"
                />
              </svg>
              使用 {{ name }} 登录
            </button>
          </form>
          <small>{{
            session.providers.length
              ? "请使用已获邀的账号。"
              : "登录服务尚未配置，请联系管理员。"
          }}</small>
        </div>
      </section>
      <Desk v-else-if="session?.user && desk" />
      <section v-else-if="session?.user && settings" class="panel account">
        <h2>登录身份</h2>
        <label
          >我的 Coowatch ID · 供主理人邀请<input
            :value="session.user.id"
            readonly
            @focus="($event.target as HTMLInputElement).select()"
        /></label>
        <p>绑定或解绑前，请先验证已有身份。解绑后需要重新登录。</p>
        <div class="row" v-for="(name, p) in accounts" :key="p">
          <strong>{{ name }}</strong>
          <nav>
            <form
              v-for="action in session.user.identities.includes(p)
                ? ['reauth', 'unbind']
                : ['bind']"
              :key="action"
              :action="
                '/auth/' + p + (action === 'unbind' ? '/unbind' : '/start')
              "
              method="post"
            >
              <input
                type="hidden"
                name="csrfmiddlewaretoken"
                :value="session.csrf"
              />
              <input type="hidden" name="purpose" :value="action" />
              <button
                :disabled="
                  action === 'unbind'
                    ? session.user.identities.length === 1
                    : !session.providers.includes(p)
                "
              >
                {{
                  action === "reauth"
                    ? "验证身份"
                    : action === "bind"
                      ? "绑定"
                      : "解绑"
                }}
              </button>
            </form>
          </nav>
        </div>
        <a v-if="session.user.staff" href="/admin/">管理后台</a>
      </section>
      <template v-else-if="session?.user">
        <section v-if="!project" class="panel">
          <p>从一款主题模板开始，或用邀请链接加入搭档的项目。</p>
          <button class="primary" @click="createProject">新建表盘</button>
        </section>
        <template v-else>
          <div class="row heading">
            <div>
              <div class="eyebrow">PRIVATE STUDIO</div>
              <h1>{{ project.name }}</h1>
            </div>
            <select
              v-if="session.user.projects.length > 1"
              v-model="project"
              @change="reload()"
              aria-label="项目"
            >
              <option
                v-for="pr in session.user.projects"
                :value="pr"
                :key="pr.id"
              >
                {{ pr.name }}
              </option>
            </select>
            <button @click="createProject">＋ 新建表盘</button
            ><small
              >{{ project.role === "owner" ? "主理人" : "搭档" }} ·
              私有项目</small
            >
          </div>
          <nav class="tabs">
            <button
              v-for="p in platforms"
              :key="p"
              :aria-pressed="p === platform"
              @click="platform = p"
            >
              {{ names[p] }}
            </button>
          </nav>
          <Editor
            v-if="workspace && editing && enabled"
            :key="project.id + platform"
            :project="project"
            :user="session.user.id"
            :platform="platform"
            :release="releases[0]"
            @packages="
              editing = false;
              reload(true);
            "
            @sync="reload(true)"
          />
          <section class="studio" v-if="workspace && (!editing || !enabled)">
            <div class="art">
              <Dial :round="platform === 'huawei'" />
              <div class="caption">设计示意 · 非实测</div>
            </div>
            <div>
              <div class="row">
                <h2>终包与实测</h2>
                <button v-if="enabled" @click="editing = true">
                  返回编辑器
                </button>
                <button
                  class="primary"
                  :disabled="!enabled"
                  @click="form = { mode: 'register' }"
                >
                  ＋ 登记终包
                </button>
              </div>
              <p v-if="!enabled">该平台试点已暂停，仅保留历史记录。</p>
              <div v-if="!releases.length" class="panel empty">
                <h3>尚未登记终包</h3>
                <p>
                  {{
                    platform === "apple"
                      ? "上传 .watchface，再用 iPhone Safari 验证添加流程。"
                      : "上传 .hwt，再记录手表显示效果和渠道试提交结果。"
                  }}
                </p>
              </div>
              <article v-for="r in releases" :key="r.id" class="panel">
                <div class="row">
                  <h3>{{ r.name }} · {{ r.version }}</h3>
                  <small>{{ r.author }} · {{ format(r.created) }}</small>
                </div>
                <p>
                  {{
                    r.platform === "apple"
                      ? "底版 " + r.base + " · 依赖 " + r.dependencies
                      : r.publisher + " · " + r.region
                  }}
                </p>
                <small>{{
                  r.seq ? "绑定主线 v" + r.seq : "未绑定设计，仅作记录"
                }}</small>
                <code>SHA-256 &nbsp; {{ r.digest }}</code>
                <nav v-if="enabled" class="actions">
                  <a
                    v-if="project.role === 'owner'"
                    :href="file(r.artifact, r.platform === 'apple')"
                    >{{
                      r.platform === "apple" ? "打开 .watchface" : "下载 .hwt"
                    }}</a
                  >
                  <button @click="form = { mode: 'test', release: r }">
                    记录实测
                  </button>
                  <button
                    v-if="r.platform === 'huawei' && project.role === 'owner'"
                    @click="form = { mode: 'trial', release: r }"
                  >
                    登记试提交
                  </button>
                </nav>
                <p v-if="!r.tests.length">等待真机实测</p>
                <button
                  v-if="r.next_tests"
                  :disabled="paging"
                  @click="older(r, 'tests')"
                >
                  更早的实测
                </button>
                <details v-for="t in r.tests" :key="t.id">
                  <summary>
                    {{ t.device }} · {{ status[t.result] }} ·
                    {{ format(t.tested_at) }}
                  </summary>
                  <p>{{ t.author }} · {{ t.watch_os }} {{ t.phone_os }}</p>
                  <p>{{ t.notes }}</p>
                  <a :href="file(t.photo)" target="_blank">查看实拍 ↗</a>
                </details>
                <button
                  v-if="r.next_trials"
                  :disabled="paging"
                  @click="older(r, 'trials')"
                >
                  更早的试提交
                </button>
                <details v-for="t in r.trials" :key="t.id">
                  <summary>
                    华为试提交 · {{ status[t.status] }} ·
                    {{ format(t.created) }}
                  </summary>
                  <p>
                    {{ t.author }} · {{ t.reference }} · {{ t.qualification }}
                  </p>
                  <p>报表取样 · {{ t.report_sample }}</p>
                  <a :href="file(t.evidence)" target="_blank">查看凭证 ↗</a>
                </details>
              </article>
              <button
                v-if="workspace.next_releases[platform]"
                :disabled="paging"
                @click="older()"
              >
                更早的终包
              </button>
            </div>
            <EntryForm
              v-if="form"
              v-bind="form"
              :head="workspace.heads[platform]"
              :platform="platform"
              :project="project"
              @close="form = undefined"
              @saved="
                form = undefined;
                reload();
              "
            />
          </section>
        </template>
      </template>
    </template>
  </main>
</template>
