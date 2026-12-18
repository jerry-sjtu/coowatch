<script setup lang="ts">
defineProps<{ round?: boolean }>();
const lines = Array.from({ length: 78 }, (_, i) => {
  const points = Array.from({ length: 90 }, (_, j) => {
    const x = j * 4 - 20;
    const y =
      143 +
      i * 2.3 +
      Math.sin(x / 54 + i / 24) * 26 +
      Math.sin(x / 29 - i / 17) * 9;
    return x + "," + y.toFixed(1);
  });
  return "M" + points.join(" L");
});
</script>
<template>
  <div class="case" :class="{ round }" aria-label="Tides watch face preview">
    <div class="glass">
      <svg
        viewBox="0 0 300 300"
        preserveAspectRatio="xMidYMid slice"
        aria-hidden="true"
      >
        <circle
          cx="150"
          cy="150"
          r="140"
          fill="none"
          stroke="#defbff"
          stroke-width="5"
          stroke-dasharray="1 13.66"
          v-if="round"
        />
        <path
          v-for="(d, i) of lines"
          :key="i"
          :d="d"
          fill="none"
          :stroke="i % 9 === 0 ? '#f8ffff' : '#7ee9ff'"
          :stroke-width="i % 9 === 0 ? 1.3 : 0.8"
          :opacity="0.45 + 0.5 * Math.cos(i / 22) ** 2"
        />
        <text
          x="150"
          y="67"
          text-anchor="middle"
          font-size="13"
          letter-spacing="3"
          fill="#c1edff"
        >
          THU 17
        </text>
        <text
          x="147"
          y="130"
          text-anchor="middle"
          letter-spacing="-4"
          font-size="70"
          font-weight="500"
          fill="white"
        >
          10:08
        </text>
      </svg>
    </div>
  </div>
</template>
<style scoped>
.case {
  width: 62%;
  aspect-ratio: 0.86;
  position: relative;
  isolation: isolate;
  border-radius: 26%;
  padding: 2.3%;
  background: linear-gradient(
    130deg,
    #e9f3fc,
    #667888 12%,
    #192234 30%,
    #b7c6cf 58%,
    #58616e 65%,
    #141b26 82%,
    #667589
  );
  box-shadow:
    0 3px 3px #0008,
    0 22px 32px -8px #0b274f70,
    inset 1px 2px 3px #ffffffbb;
}
.case:before {
  content: "";
  position: absolute;
  right: -4%;
  width: 6%;
  height: 20%;
  top: 40%;
  border-radius: 30%;
  background: repeating-linear-gradient(#343946 0 1px, #8196a9 2px 3px);
  box-shadow: inset 2px 0 5px #090e19;
  z-index: -1;
}
.glass {
  position: relative;
  height: 100%;
  border-radius: 25%;
  border: clamp(4px, 0.65vw, 11px) solid #080c11;
  overflow: hidden;
  background: radial-gradient(
    ellipse at 68% 90%,
    #065eb6 0%,
    #0a508f 28%,
    #082d57 52%,
    #001027 84%
  );
}
.glass:after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(138deg, #ffffff31, transparent 42%);
  box-shadow: inset 0 2px 4px #ffffff24;
  border-radius: inherit;
}
.round {
  aspect-ratio: 1;
  width: 70%;
}
.round,
.round .glass {
  border-radius: 50%;
}
svg {
  width: 100%;
  height: 100%;
  font-family: Arial, sans-serif;
}
</style>
