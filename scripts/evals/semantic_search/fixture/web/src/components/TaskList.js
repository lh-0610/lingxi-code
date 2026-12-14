// Task list with a search box.
import { fetchTasks } from "../api.js";

// 搜索框防抖：用户停止输入 wait 毫秒后才真正执行，避免每敲一个字就请求一次
export function debounce(fn, wait = 300) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

function renderItem(task) {
  const li = document.createElement("li");
  li.className = task.done ? "task done" : "task";
  li.textContent = task.title;
  if (task.due) {
    const due = document.createElement("time");
    due.dateTime = task.due;
    due.textContent = new Date(task.due).toLocaleDateString();
    li.appendChild(due);
  }
  return li;
}

export class TaskList {
  constructor(root) {
    this.root = root;
    this.list = root.querySelector("ul");
    this.input = root.querySelector("input[type=search]");
    this.input.addEventListener("input", debounce(() => this.refresh(this.input.value)));
  }

  async refresh(query = "") {
    const tasks = await fetchTasks(query ? { q: query } : {});
    this.list.replaceChildren(...tasks.map(renderItem));
    this.root.dataset.count = String(tasks.length);
  }
}
