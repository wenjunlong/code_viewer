import { UserController } from "./api";

function renderUser(user) {
  document.querySelector("#user-name").textContent = user.name;
}

export function boot() {
  const controller = new UserController();
  controller.load("fixture-user").then(renderUser);
}

boot();
