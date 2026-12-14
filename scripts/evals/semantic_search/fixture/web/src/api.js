// Browser-side API helpers for the TaskHub web app.
const API_URL = "/api/v1";

export async function fetchTasks(filter = {}) {
  const params = new URLSearchParams(filter);
  const resp = await fetch(`${API_URL}/tasks?${params}`, { credentials: "include" });
  if (!resp.ok) {
    throw new Error(`failed to load tasks: ${resp.status}`);
  }
  return resp.json();
}

export async function saveTask(task) {
  const resp = await fetch(`${API_URL}/tasks/${task.id}`, {
    method: "PUT",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(task),
  });
  if (!resp.ok) {
    throw new Error(`failed to save task ${task.id}: ${resp.status}`);
  }
  return resp.json();
}

// 上传头像图片；fetch 拿不到上传进度，所以用 XMLHttpRequest，把已传百分比回调给界面显示进度条
export function uploadAvatar(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}/me/avatar`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => (xhr.status < 300 ? resolve(JSON.parse(xhr.responseText)) : reject(new Error(xhr.statusText)));
    xhr.onerror = () => reject(new Error("network error"));
    const form = new FormData();
    form.append("avatar", file);
    xhr.send(form);
  });
}
