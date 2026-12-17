import { createApp } from "vue";
import App from "./App.vue";
import "./style.css";
if (location.pathname.startsWith("/w/")) {
  import("./Work.vue").then(({ default: Work }) =>
    createApp(Work).mount("#app"),
  );
} else createApp(App).mount("#app");
import "./studio/style.css";
