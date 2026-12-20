<script setup lang="ts">
import Dial from "./Dial.vue";

defineProps<{
  signedIn?: boolean;
  userName?: string;
}>();

const emit = defineEmits<{
  login: [];
  dashboard: [];
  studio: [];
}>();

const currentYear = new Date().getFullYear();

const platforms = [
  {
    id: "huawei",
    name: "Huawei Watch",
    format: ".hwt",
    description:
      "Author theme packages, track channel trial submissions, and export production-ready projects for owner review.",
  },
  {
    id: "apple",
    name: "Apple Watch",
    format: ".watchface",
    description:
      "Validate face bundles with base and dependency metadata, plus direct iPhone Safari installation links.",
  },
  {
    id: "wearos",
    name: "Wear OS",
    format: "WFF · .apk / .aab",
    description:
      "Design Watch Face Format layouts and run automated cloud compilation with reproducible artifact hashing.",
  },
  {
    id: "garmin",
    name: "Garmin",
    format: "Connect IQ · .iq / .prg",
    description:
      "Trigger cloud builds targeting Connect IQ packages and verify every release on real hardware.",
  },
] as const;

const features = [
  {
    id: "studio",
    title: "Cross-Platform Watch Face Studio",
    description:
      "Visual editor with platform-aware layouts, layer controls, and master sync across Huawei, Apple, Wear OS, and Garmin projects.",
  },
  {
    id: "compiler",
    title: "Cloud Compilation & Packaging",
    description:
      "Run automated cloud builds for supported targets, validate uploaded bundles, and generate deterministic artifact hashes.",
  },
  {
    id: "qa",
    title: "Real-Device Testing & Batch Logs",
    description:
      "Capture photo proof, watch and phone OS versions, pass/fail outcomes, and batch release QA logs in one structured timeline.",
  },
  {
    id: "versioning",
    title: "Collaborative Versioning & Signing",
    description:
      "Propose and review mainline revisions with teammates, bind builds to exact versions, and verify releases with SHA-256 sign-off.",
  },
  {
    id: "ai",
    title: "AI-Assisted Generation & Push",
    description:
      "Prototype watch face concepts and background artwork rapidly, then route previews through the mobile push pipeline.",
  },
  {
    id: "publishing",
    title: "Publishing, Dashboard & Payouts",
    description:
      "Manage catalog listings, shareable previews, API keys, usage limits, team invites, and creator payout statements.",
  },
] as const;

const steps = [
  {
    number: "01",
    title: "Design",
    description:
      "Create a new watch face from a layout template in Studio, iterate with collaborators, and prototype visual assets fast.",
  },
  {
    number: "02",
    title: "Build & Test",
    description:
      "Compile in the cloud or upload a package, inspect checksums, and record real-device batch tests with photo proof.",
  },
  {
    number: "03",
    title: "Sign & Publish",
    description:
      "Bind approved builds to the mainline with SHA-256 sign-off, publish catalog listings, and track creator statements.",
  },
] as const;

function scrollToSection(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
}
</script>

<template>
  <div class="home">
    <section class="hero" aria-labelledby="home-hero-title">
      <div class="hero-copy">
        <div class="eyebrow">WATCH FACE PLATFORM</div>
        <h1 id="home-hero-title">
          Build, test, and ship watch faces from one studio.
        </h1>
        <p class="hero-lead">
          Coowatch unifies cross-platform design, cloud compilation, real-device
          QA, collaborative SHA-256 signing, and creator payouts for modern
          watch face teams.
        </p>
        <div class="hero-actions">
          <template v-if="signedIn">
            <button type="button" class="btn-primary" @click="emit('dashboard')">
              Open Dashboard
            </button>
            <button type="button" class="btn-secondary" @click="emit('studio')">
              Open Studio
            </button>
            <a
              class="btn-link"
              href="#features"
              @click.prevent="scrollToSection('features')"
            >
              Explore Features
            </a>
          </template>
          <template v-else>
            <button type="button" class="btn-primary" @click="emit('login')">
              Sign in / Register with Invite
            </button>
            <button
              type="button"
              class="btn-secondary"
              @click="scrollToSection('features')"
            >
              Explore Features
            </button>
          </template>
        </div>
        <p v-if="signedIn && userName" class="welcome-note">
          Signed in as <strong>{{ userName }}</strong>
        </p>
        <ul class="hero-meta" aria-label="Platform highlights">
          <li>4 target ecosystems</li>
          <li>SHA-256 artifact signing</li>
          <li>Invite-only Creator Pilot</li>
        </ul>
      </div>

      <div class="hero-visual" aria-label="Coowatch studio preview">
        <div class="visual-ring visual-ring-a" aria-hidden="true"></div>
        <div class="visual-ring visual-ring-b" aria-hidden="true"></div>
        <div class="dial-frame">
          <Dial round />
        </div>
        <div class="capability-chips" aria-label="Key capabilities">
          <span class="chip chip-tl">
            <span class="chip-dot" aria-hidden="true"></span>
            4 Platforms · Native Exports
          </span>
          <span class="chip chip-tr">Cloud Builds Ready</span>
          <span class="chip chip-bl">Real-Device Batch QA</span>
          <span class="chip chip-br">
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path
                d="M8 1.5l5 2v4c0 3.3-2.2 6.1-5 7-2.8-.9-5-3.7-5-7v-4l5-2z"
                fill="none"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linejoin="round"
              />
              <path
                d="M5.6 8.1l1.7 1.7 3.2-3.4"
                fill="none"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            SHA-256 Verified
          </span>
        </div>
      </div>
    </section>

    <section id="platforms" class="section" aria-labelledby="platforms-title">
      <div class="section-head">
        <div class="eyebrow">SUPPORTED PLATFORMS</div>
        <h2 id="platforms-title">One workspace. Four watch ecosystems.</h2>
        <p class="section-sub">
          Keep design revisions, package hashes, and hardware test records
          aligned across every store format you ship.
        </p>
      </div>
      <div class="platforms-grid">
        <article
          v-for="item in platforms"
          :key="item.id"
          class="card platform-card"
        >
          <div class="platform-top">
            <div class="icon-badge" aria-hidden="true">
              <svg v-if="item.id === 'huawei'" viewBox="0 0 24 24" width="22" height="22">
                <circle cx="12" cy="12" r="7.5" fill="none" stroke="currentColor" stroke-width="1.8" />
                <path d="M9 4.7V2.8h6v1.9M9 19.3v1.9h6v-1.9M12 8.5v3.6l2.4 1.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <svg v-else-if="item.id === 'apple'" viewBox="0 0 24 24" width="22" height="22">
                <rect x="6" y="5" width="12" height="14" rx="4" fill="none" stroke="currentColor" stroke-width="1.8" />
                <path d="M9 5V2.8h6V5M9 19v2.2h6V19M18 10h1.5v4H18M12 9.2v2.9l2 1.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <svg v-else-if="item.id === 'wearos'" viewBox="0 0 24 24" width="22" height="22">
                <circle cx="12" cy="12" r="7.5" fill="none" stroke="currentColor" stroke-width="1.8" />
                <circle cx="12" cy="12" r="2.2" fill="currentColor" />
                <path d="M19.5 12H21M12 4.5V2.8M12 21.2v-1.7M8.8 15.2L6.8 17.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
              </svg>
              <svg v-else viewBox="0 0 24 24" width="22" height="22">
                <circle cx="12" cy="12" r="7.5" fill="none" stroke="currentColor" stroke-width="1.8" />
                <path d="M12 7.5v4.5l3 1.5M5.2 8.2L3.8 7M18.8 8.2L20.2 7M5.2 15.8L3.8 17M18.8 15.8L20.2 17" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </div>
            <span class="format-pill">{{ item.format }}</span>
          </div>
          <h3>{{ item.name }}</h3>
          <p>{{ item.description }}</p>
        </article>
      </div>
    </section>

    <section id="features" class="section" aria-labelledby="features-title">
      <div class="section-head">
        <div class="eyebrow">CORE FEATURES</div>
        <h2 id="features-title">
          Built for the full watch face delivery lifecycle.
        </h2>
        <p class="section-sub">
          Everything from early visual iteration to signed releases, API
          credentials, and creator revenue statements.
        </p>
      </div>
      <div class="features-grid">
        <article
          v-for="feature in features"
          :key="feature.id"
          class="card feature-card"
        >
          <div class="icon-badge" aria-hidden="true">
            <svg v-if="feature.id === 'studio'" viewBox="0 0 24 24" width="22" height="22">
              <rect x="3" y="4" width="18" height="16" rx="3" fill="none" stroke="currentColor" stroke-width="1.8" />
              <path d="M8 4v16M13 9h5M13 13h5M13 17h3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
            <svg v-else-if="feature.id === 'compiler'" viewBox="0 0 24 24" width="22" height="22">
              <path d="M7 18a4 4 0 0 1-.8-7.9A5.5 5.5 0 0 1 17 8.5a3.8 3.8 0 0 1 .5 7.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
              <path d="M12 12v8m0 0l-2.5-2.5M12 20l2.5-2.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="feature.id === 'qa'" viewBox="0 0 24 24" width="22" height="22">
              <rect x="6" y="3" width="12" height="18" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.8" />
              <path d="M9.5 11.5l1.8 1.8 3.7-3.8M10 17.5h4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="feature.id === 'versioning'" viewBox="0 0 24 24" width="22" height="22">
              <circle cx="6.5" cy="6.5" r="2.5" fill="none" stroke="currentColor" stroke-width="1.8" />
              <circle cx="6.5" cy="17.5" r="2.5" fill="none" stroke="currentColor" stroke-width="1.8" />
              <circle cx="17.5" cy="9.5" r="2.5" fill="none" stroke="currentColor" stroke-width="1.8" />
              <path d="M6.5 9v6M9 17.5c4.5 0 8.5-1.6 8.5-5.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
            </svg>
            <svg v-else-if="feature.id === 'ai'" viewBox="0 0 24 24" width="22" height="22">
              <path d="M12 3l1.7 4.8L18.5 9.5l-4.8 1.7L12 16l-1.7-4.8L5.5 9.5l4.8-1.7L12 3z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" />
              <path d="M19 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
            </svg>
            <svg v-else viewBox="0 0 24 24" width="22" height="22">
              <path d="M4 19h16M7 16v-5M12 16V7M17 16v-3" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
              <rect x="4" y="4" width="16" height="15" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.4" stroke-opacity="0.3" />
            </svg>
          </div>
          <h3>{{ feature.title }}</h3>
          <p>{{ feature.description }}</p>
        </article>
      </div>
    </section>

    <section id="how-it-works" class="section" aria-labelledby="workflow-title">
      <div class="section-head">
        <div class="eyebrow">HOW IT WORKS</div>
        <h2 id="workflow-title">From concept to release in three steps.</h2>
      </div>
      <ol class="steps-grid">
        <li v-for="step in steps" :key="step.number" class="card step-card">
          <span class="step-num">{{ step.number }}</span>
          <h3>{{ step.title }}</h3>
          <p>{{ step.description }}</p>
        </li>
      </ol>
    </section>

    <section class="cta-banner" aria-labelledby="cta-title">
      <div class="cta-copy">
        <div class="cta-eyebrow">CREATOR PILOT</div>
        <h2 id="cta-title">
          {{
            signedIn
              ? "Continue building in your workspace."
              : "Ready to streamline your next watch face release?"
          }}
        </h2>
        <p>
          {{
            signedIn
              ? "Review projects, API keys, usage quotas, and team invites in Dashboard, or jump straight back into Studio."
              : "Existing members can sign in right away. New creators join with an invite code using Google or GitHub."
          }}
        </p>
      </div>
      <div class="cta-actions">
        <template v-if="signedIn">
          <button type="button" class="btn-light" @click="emit('dashboard')">
            Open Dashboard
          </button>
          <button type="button" class="btn-ghost" @click="emit('studio')">
            Open Studio
          </button>
        </template>
        <template v-else>
          <button type="button" class="btn-light" @click="emit('login')">
            Sign in / Register with Invite
          </button>
          <button
            type="button"
            class="btn-ghost"
            @click="scrollToSection('platforms')"
          >
            View Platforms
          </button>
        </template>
      </div>
    </section>

    <footer class="home-footer">
      <div class="footer-brand">
        <div class="footer-logo">
          <svg viewBox="0 0 36 36" width="26" height="26" aria-hidden="true">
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
            />
          </svg>
          <span>Coowatch</span>
        </div>
        <p>Cross-platform watch face studio, cloud builds, QA, and payouts.</p>
      </div>
      <nav class="footer-links" aria-label="Footer navigation">
        <a href="#platforms" @click.prevent="scrollToSection('platforms')"
          >Platforms</a
        >
        <a href="#features" @click.prevent="scrollToSection('features')"
          >Features</a
        >
        <a href="#how-it-works" @click.prevent="scrollToSection('how-it-works')"
          >How It Works</a
        >
        <button
          v-if="signedIn"
          type="button"
          class="footer-btn"
          @click="emit('dashboard')"
        >
          Dashboard
        </button>
        <button
          v-if="signedIn"
          type="button"
          class="footer-btn"
          @click="emit('studio')"
        >
          Studio
        </button>
        <button
          v-else
          type="button"
          class="footer-btn"
          @click="emit('login')"
        >
          Sign in
        </button>
      </nav>
      <div class="footer-meta">
        © {{ currentYear }} Coowatch · Watch Face Platform
      </div>
    </footer>
  </div>
</template>

<style scoped>
.home {
  display: flex;
  flex-direction: column;
  gap: 56px;
  padding-bottom: 16px;
  color: #14273c;
}

.eyebrow {
  font-size: 0.72rem;
  font-weight: 700;
  letter-spacing: 0.18em;
  color: #175bd7;
}

h1,
h2,
h3 {
  margin: 0;
  color: #14273c;
  letter-spacing: -0.025em;
  text-wrap: balance;
}

p {
  margin: 0;
  color: #5c6c81;
  line-height: 1.6;
  text-wrap: pretty;
}

/* Hero */
.hero {
  display: grid;
  grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr);
  align-items: center;
  gap: 40px;
  background: #ffffff;
  border: 1px solid #dfe5ee;
  border-radius: 24px;
  box-shadow: 0 12px 36px #1730510b;
  overflow: hidden;
  padding: 44px;
}

.hero-copy {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 18px;
}

.hero-copy h1 {
  font-size: clamp(1.95rem, 1.2rem + 2.2vw, 3.1rem);
  line-height: 1.12;
  max-width: 18ch;
}

.hero-lead {
  font-size: clamp(0.98rem, 0.92rem + 0.25vw, 1.1rem);
  max-width: 52ch;
}

.hero-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-top: 6px;
}

.btn-primary,
.btn-secondary,
.btn-light,
.btn-ghost {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-block-size: 46px;
  padding: 11px 20px;
  border-radius: 12px;
  font: inherit;
  font-size: 0.95rem;
  font-weight: 600;
  cursor: pointer;
  transition:
    background-color 0.18s ease,
    border-color 0.18s ease,
    color 0.18s ease,
    box-shadow 0.18s ease;
}

.btn-primary {
  background: #145ede;
  color: #ffffff;
  border: 1px solid #145ede;
  box-shadow: 0 6px 18px #145ede2c;
}

.btn-primary:hover {
  background: #0d4ec2;
  border-color: #0d4ec2;
  color: #ffffff;
}

.btn-secondary {
  background: #ffffff;
  color: #14273c;
  border: 1px solid #cfd8e4;
}

.btn-secondary:hover {
  background: #eaf2ff;
  border-color: #bed2ec;
  color: #1451b6;
}

.btn-link {
  padding: 8px 6px;
  font-size: 0.92rem;
  font-weight: 600;
  color: #175bd7;
  text-decoration: none;
}

.btn-link:hover {
  text-decoration: underline;
}

.btn-light {
  background: #ffffff;
  color: #14366b;
  border: 1px solid #ffffff;
}

.btn-light:hover {
  background: #edf3ff;
  color: #0d3a8a;
  border-color: #edf3ff;
}

.btn-ghost {
  background: #ffffff14;
  color: #ffffff;
  border: 1px solid #ffffff4d;
}

.btn-ghost:hover {
  background: #ffffff29;
  color: #ffffff;
  border-color: #ffffff80;
}

.welcome-note {
  font-size: 0.88rem;
  color: #5c6c81;
}

.welcome-note strong {
  color: #14273c;
}

.hero-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  margin: 6px 0 0;
  padding: 16px 0 0;
  list-style: none;
  border-top: 1px solid #e7ecf3;
  width: 100%;
  font-size: 0.86rem;
  color: #4f6278;
}

.hero-meta li {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}

.hero-meta li::before {
  content: "";
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #145ede;
  flex-shrink: 0;
}

/* Hero visual showcase */
.hero-visual {
  position: relative;
  isolation: isolate;
  display: grid;
  place-items: center;
  aspect-ratio: 1 / 0.96;
  border-radius: 22px;
  overflow: hidden;
  padding: 28px;
  background:
    radial-gradient(ellipse at 65% 22%, #eefbff, transparent 54%),
    linear-gradient(135deg, #98bce0 0%, #c6def5 45%, #8bb3dc 100%);
  border: 1px solid #cfe0f2;
}

.visual-ring {
  position: absolute;
  width: 120%;
  aspect-ratio: 1;
  border-radius: 46%;
  box-shadow:
    0 0 0 24px #ffffff1c,
    0 0 0 50px #ffffff18,
    0 0 0 76px #ffffff1f;
  z-index: -1;
  pointer-events: none;
}

.visual-ring-a {
  left: -40%;
  bottom: -78%;
  transform: rotate(-22deg);
}

.visual-ring-b {
  right: -46%;
  top: -80%;
  transform: rotate(18deg);
}

.dial-frame {
  display: grid;
  place-items: center;
  width: 100%;
  max-width: 290px;
}

.dial-frame :deep(.case.round) {
  width: 72%;
}

.capability-chips {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.chip {
  position: absolute;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: 999px;
  background: #ffffffee;
  border: 1px solid #dfe7f2;
  box-shadow: 0 8px 22px #102a4a1a;
  color: #14273c;
  font-size: 0.75rem;
  font-weight: 600;
  line-height: 1.2;
}

.chip-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #145ede;
  flex-shrink: 0;
}

.chip-tl {
  top: 18px;
  left: 18px;
}

.chip-tr {
  top: 18px;
  right: 18px;
}

.chip-bl {
  bottom: 18px;
  left: 18px;
}

.chip-br {
  bottom: 18px;
  right: 18px;
  color: #1451b6;
}

/* Sections */
.section {
  display: flex;
  flex-direction: column;
  gap: 24px;
  scroll-margin-top: 24px;
}

.section-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 62ch;
}

.section-head h2 {
  font-size: clamp(1.45rem, 1.1rem + 1.2vw, 2.05rem);
  line-height: 1.2;
}

.section-sub {
  font-size: 0.98rem;
}

/* Cards */
.card {
  background: #ffffff;
  border: 1px solid #dfe5ee;
  border-radius: 20px;
  padding: 24px;
  box-shadow: 0 6px 24px #17305106;
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition:
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.card:hover {
  border-color: #c2d4ec;
  box-shadow: 0 12px 28px #1730510e;
}

@media (prefers-reduced-motion: no-preference) {
  .card {
    transition:
      border-color 0.18s ease,
      box-shadow 0.18s ease,
      transform 0.18s ease;
  }

  .card:hover {
    transform: translateY(-2px);
  }
}

.card h3 {
  font-size: 1.06rem;
  line-height: 1.3;
}

.card p {
  font-size: 0.92rem;
}

.icon-badge {
  display: inline-grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: #eaf2ff;
  color: #175bd7;
  flex-shrink: 0;
}

/* Supported platforms */
.platforms-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 18px;
}

.platform-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.format-pill {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  background: #f4f6f9;
  border: 1px solid #dfe5ee;
  color: #2f4359;
  font-size: 0.72rem;
  font-weight: 600;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

/* Features grid */
.features-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 18px;
}

/* Workflow steps */
.steps-grid {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 18px;
}

.step-card {
  position: relative;
}

.step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: fit-content;
  min-width: 42px;
  padding: 5px 10px;
  border-radius: 10px;
  background: #eaf2ff;
  color: #145ede;
  font-size: 0.8rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

/* CTA Banner */
.cta-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 28px;
  padding: 36px 40px;
  border-radius: 24px;
  background: linear-gradient(135deg, #10243d 0%, #143f7d 56%, #145ede 100%);
  box-shadow: 0 18px 40px #10243d26;
  color: #ffffff;
}

.cta-copy {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 56ch;
}

.cta-eyebrow {
  font-size: 0.72rem;
  font-weight: 700;
  letter-spacing: 0.18em;
  color: #b7d5ff;
}

.cta-copy h2 {
  color: #ffffff;
  font-size: clamp(1.4rem, 1.05rem + 1vw, 1.9rem);
  line-height: 1.22;
}

.cta-copy p {
  color: #dce9fc;
  font-size: 0.96rem;
}

.cta-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  flex-shrink: 0;
}

/* Footer */
.home-footer {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) auto;
  align-items: center;
  gap: 20px 32px;
  padding: 28px 4px 8px;
  border-top: 1px solid #dfe5ee;
}

.footer-brand {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.footer-logo {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 1.15rem;
  font-weight: 700;
  letter-spacing: -0.04em;
  color: #14273c;
}

.footer-logo svg {
  color: #175bd7;
}

.footer-brand p {
  font-size: 0.88rem;
}

.footer-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
}

.footer-links a,
.footer-btn {
  font: inherit;
  font-size: 0.9rem;
  font-weight: 600;
  color: #3a5068;
  text-decoration: none;
  background: none;
  border: none;
  padding: 4px 2px;
  cursor: pointer;
}

.footer-links a:hover,
.footer-btn:hover {
  color: #145ede;
  background: none;
}

.footer-meta {
  grid-column: 1 / -1;
  font-size: 0.82rem;
  color: #5c6c81;
}

/* Focus visibility */
.home button:focus-visible,
.home a:focus-visible {
  outline: 2px solid #145ede;
  outline-offset: 2px;
}

/* Responsive breakpoints */
@media (max-width: 1024px) {
  .hero-visual {
    aspect-ratio: auto;
    padding: 24px 18px 20px;
    gap: 18px;
  }

  .capability-chips {
    position: static;
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
    pointer-events: auto;
  }

  .chip {
    position: static;
    font-size: 0.72rem;
  }

  .platforms-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .features-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 760px) {
  .home {
    gap: 40px;
  }

  .hero {
    grid-template-columns: 1fr;
    padding: 24px;
    gap: 28px;
    border-radius: 20px;
  }

  .hero-copy h1 {
    max-width: none;
  }

  .hero-actions {
    width: 100%;
  }

  .hero-actions .btn-primary,
  .hero-actions .btn-secondary {
    width: 100%;
  }

  .hero-visual {
    aspect-ratio: auto;
    padding: 24px 18px 20px;
    gap: 18px;
  }

  .dial-frame {
    max-width: 220px;
  }

  .dial-frame :deep(.case.round) {
    width: 78%;
  }

  .capability-chips {
    position: static;
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
    pointer-events: auto;
  }

  .chip {
    position: static;
    font-size: 0.72rem;
  }

  .platforms-grid,
  .features-grid,
  .steps-grid {
    grid-template-columns: 1fr;
  }

  .card {
    padding: 20px;
    border-radius: 18px;
  }

  .cta-banner {
    flex-direction: column;
    align-items: flex-start;
    padding: 26px 22px;
    border-radius: 20px;
  }

  .cta-actions {
    width: 100%;
  }

  .cta-actions .btn-light,
  .cta-actions .btn-ghost {
    width: 100%;
  }

  .home-footer {
    grid-template-columns: 1fr;
  }
}
</style>
