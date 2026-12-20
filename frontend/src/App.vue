<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, defineAsyncComponent } from "vue";
import {
  api,
  exportRevisionUrl,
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
  const name = prompt("Enter a name for the new watch face");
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
const platforms: Platform[] = ["huawei", "apple", "wearos", "garmin"];
const names: Record<Platform, string> = {
  huawei: "Huawei Watch",
  apple: "Apple Watch",
  wearos: "Wear OS",
  garmin: "Garmin",
};
const accounts: Record<string, string> = {
  google: "Google",
  apple: "Apple ID",
  github: "GitHub",
};
const hiddenLoginProviders = new Set(["apple"]);
const loginAccounts = computed<Record<string, string>>(() =>
  Object.fromEntries(
    Object.entries(accounts).filter(([p]) => !hiddenLoginProviders.has(p)),
  ),
);
const messages: Record<string, string> = {
  invite:
    "This account is not registered yet. Enter an invite code and sign in with Google or GitHub.",
  invite_invalid: "Invalid, expired, or used-up invite code.",
  invite_provider: "New account registration only supports Google or GitHub.",
  cancel: "Authorization canceled.",
  denied: "Authorization failed; verify your identity and try again.",
  bind: "New identity linked.",
  reauth: "Complete this action within 5 minutes of verifying your existing identity.",
};
const status: Record<string, string> = {
  pass: "Passed",
  fail: "Failed",
  blocked: "Blocked",
  submitted: "Submitted",
  accepted: "Approved",
  rejected: "Rejected",
};
const auth = new URLSearchParams(location.search).get("auth") || "";
const settings = ref(["reauth", "bind"].includes(auth));
const notice = ref(messages[auth] || "");
const inviteCode = ref("");
const error = ref("");
const releases = computed(
  () =>
    workspace.value?.releases.filter((r) => r.platform === platform.value) ??
    [],
);
const enabled = computed(() =>
  workspace.value?.enabled.includes(platform.value),
);
const closedOsHead = computed(() => {
  if (
    project.value?.role !== "owner" ||
    (platform.value !== "huawei" && platform.value !== "apple")
  )
    return undefined;
  return workspace.value?.heads[platform.value];
});
const form = ref<{ mode: "test" | "trial" | "register"; release?: Release }>();
const format = (value: string) =>
  new Date(value).toLocaleString("en-US", {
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
      if (!response.ok) throw new Error("Preview expired or revoked");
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
        {{ desk ? "Studio" : "Publishing & Payouts" }}
      </button>
      <button
        class="plain"
        @click="
          desk = false;
          settings = !settings;
        "
      >
        {{
          settings ? "Back to Studio" : session.user.name + " · Account"
        }}</button><button @click="signout">Sign out</button>
    </nav>
    <small v-else>Creator Pilot</small>
  </header>
  <main :class="{ workspace: session?.user }">
    <section v-if="preview" class="panel" style="text-align: center">
      <h2>Read-only Preview</h2>
      <img
        v-if="previewUrl"
        :src="previewUrl"
        style="max-width: 100%"
        alt="Watch face preview"
      />
      <p v-if="error">{{ error }}</p>
      <a href="/">Go to Studio</a>
    </section>
    <template v-else>
      <div class="panel" v-if="invite">
        <p>
          {{
            session?.user
              ? "You received a project invitation. Please confirm to join."
              : "Sign in with the invited account first, then confirm to join."
          }}
        </p>
        <button v-if="session?.user" class="primary" @click="join">
          Accept Invite</button
        ><button @click="clearInvite">Dismiss</button>
      </div>
      <p v-if="error" role="alert">
        {{ error }} <button @click="init">Retry</button>
      </p>
      <p v-if="notice" class="notice" role="status">
        {{ notice }} <button class="plain" @click="notice = ''">Close</button>
      </p>
      <p v-if="!session && !error">Opening studio…</p>
      <section v-else-if="session && !session.user" class="login">
        <div class="art">
          <div class="orbit"></div>
          <Dial round />
          <div class="caption">
            <strong>Tides</strong><span>TIDES &nbsp; / &nbsp; 01</span>
          </div>
        </div>
        <div class="signin">
          <div class="eyebrow">CREATOR STUDIO</div>
          <h1>Sign in to Watch Face Studio</h1>
          <p>Manage watch face versions with collaborators and log real-device tests.</p>
          <label class="invite-field">
            <span>Invite code <small class="hint">(new accounts only)</small></span>
            <input
              v-model="inviteCode"
              type="text"
              autocomplete="off"
              autocapitalize="characters"
              spellcheck="false"
              maxlength="64"
              placeholder="Enter invite code to register"
            />
          </label>
          <form
            v-for="(name, p) in loginAccounts"
            :key="p"
            :action="'/auth/' + p + '/start'"
            method="post"
          >
            <input
              type="hidden"
              name="csrfmiddlewaretoken"
              :value="session.csrf"
            />
            <input
              type="hidden"
              name="invite_code"
              :value="inviteCode.trim()"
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
              Continue with {{ name }}
            </button>
          </form>
          <small>{{
            session.providers.length
              ? "Existing users can sign in directly. New accounts need an invite code with Google or GitHub."
              : "Sign-in providers are not configured; contact an administrator."
          }}</small>
          <div v-if="session.demo" class="demo-login">
            <small>Local Demo Sign-In</small>
            <div class="demo-actions">
              <form
                v-for="[role, label] in [
                  ['owner', 'Demo Owner'],
                  ['collaborator', 'Demo Collaborator'],
                  ['reviewer', 'Demo Reviewer'],
                ]"
                :key="role"
                action="/auth/demo"
                method="post"
              >
                <input
                  type="hidden"
                  name="csrfmiddlewaretoken"
                  :value="session.csrf"
                />
                <input type="hidden" name="role" :value="role" />
                <button>{{ label }}</button>
              </form>
            </div>
          </div>
        </div>
      </section>
      <Desk v-else-if="session?.user && desk" />
      <section v-else-if="session?.user && settings" class="panel account">
        <h2>Sign-in Identities</h2>
        <label
          >My Coowatch ID · Share with project owner for invites<input
            :value="session.user.id"
            readonly
            @focus="($event.target as HTMLInputElement).select()"
        /></label>
        <p>Verify an existing identity before linking or unlinking. Unlinking requires signing in again.</p>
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
                    ? "Verify"
                    : action === "bind"
                      ? "Link"
                      : "Unlink"
                }}
              </button>
            </form>
          </nav>
        </div>
        <a v-if="session.user.staff" href="/admin/">Admin Console</a>
      </section>
      <template v-else-if="session?.user">
        <section v-if="!project" class="panel">
          <p>Start from a theme template, or join a collaborator's project via an invite link.</p>
          <button class="primary" @click="createProject">New Watch Face</button>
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
              aria-label="Project"
            >
              <option
                v-for="pr in session.user.projects"
                :value="pr"
                :key="pr.id"
              >
                {{ pr.name }}
              </option>
            </select>
            <button @click="createProject">+ New Watch Face</button
            ><small
              >{{ project.role === "owner" ? "Owner" : "Collaborator" }} ·
              Private Project</small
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
              <Dial :round="platform === 'huawei' || platform === 'wearos' || platform === 'garmin'" />
              <div class="caption">Design Preview · Not Tested</div>
            </div>
            <div>
              <div class="row">
                <h2>Packages &amp; Tests</h2>
                <button v-if="enabled" @click="editing = true">
                  Back to Editor
                </button>
                <a
                  v-if="closedOsHead"
                  class="export-link"
                  :href="exportRevisionUrl(closedOsHead.id)"
                  >Export Production Project (.zip) ↓</a
                >
                <button
                  class="primary"
                  :disabled="!enabled"
                  @click="form = { mode: 'register' }"
                >
                  + Register Package
                </button>
              </div>
              <p v-if="!enabled">Pilot for this platform is paused; historical records remain read-only.</p>
              <div v-if="!releases.length" class="panel empty">
                <h3>No packages registered yet</h3>
                <p>
                  {{
                    platform === "apple"
                      ? "Upload a .watchface file, then verify the installation flow in iPhone Safari."
                      : platform === "wearos"
                        ? "Run a Wear OS Cloud Build in the editor or upload an .apk / .aab package, then log real-device display results."
                        : platform === "garmin"
                          ? "Run a Garmin Cloud Build in the editor or upload a .iq / .prg package, then log real-device display results."
                          : "Upload a .hwt file, then log real-device display results and channel trial submissions."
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
                      ? "Base " + r.base + " · Dependencies " + r.dependencies
                      : r.publisher + " · " + r.region
                  }}
                </p>
                <small>{{
                  r.seq ? "Bound to mainline v" + r.seq : "Unbound to design; record only"
                }}</small>
                <code>SHA-256 &nbsp; {{ r.digest }}</code>
                <nav v-if="enabled" class="actions">
                  <a
                    v-if="project.role === 'owner'"
                    :href="file(r.artifact, r.platform === 'apple')"
                    >{{
                      r.platform === "apple"
                        ? "Open .watchface"
                        : r.platform === "wearos"
                          ? "Download .apk / .aab"
                          : r.platform === "garmin"
                            ? "Download .iq / .prg"
                            : "Download .hwt"
                    }}</a
                  >
                  <button @click="form = { mode: 'test', release: r }">
                    Log Device Test
                  </button>
                  <button
                    v-if="r.platform === 'huawei' && project.role === 'owner'"
                    @click="form = { mode: 'trial', release: r }"
                  >
                    Log Trial Submission
                  </button>
                </nav>
                <p v-if="!r.tests.length">Awaiting device test</p>
                <button
                  v-if="r.next_tests"
                  :disabled="paging"
                  @click="older(r, 'tests')"
                >
                  Older tests
                </button>
                <details v-for="t in r.tests" :key="t.id">
                  <summary>
                    {{ t.device }} · {{ status[t.result] }} ·
                    {{ format(t.tested_at) }}
                    <span v-if="t.batch_id" class="badge badge-batch">
                      Batch · {{ t.batch_id.slice(0, 8) }}
                    </span>
                  </summary>
                  <p>
                    {{ t.author }} · {{ t.watch_os }} {{ t.phone_os }}
                    <span v-if="t.batch_id">· Batch {{ t.batch_id }}</span>
                  </p>
                  <p>{{ t.notes }}</p>
                  <a :href="file(t.photo)" target="_blank">View Photo ↗</a>
                </details>
                <button
                  v-if="r.next_trials"
                  :disabled="paging"
                  @click="older(r, 'trials')"
                >
                  Older trial submissions
                </button>
                <details v-for="t in r.trials" :key="t.id">
                  <summary>
                    Huawei Trial · {{ status[t.status] }} ·
                    {{ format(t.created) }}
                  </summary>
                  <p>
                    {{ t.author }} · {{ t.reference }} · {{ t.qualification }}
                  </p>
                  <p>Report sample · {{ t.report_sample }}</p>
                  <a :href="file(t.evidence)" target="_blank">View Proof ↗</a>
                </details>
              </article>
              <button
                v-if="workspace.next_releases[platform]"
                :disabled="paging"
                @click="older()"
              >
                Older packages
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
