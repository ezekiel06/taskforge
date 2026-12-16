// Drag-and-drop reorder for open tasks (SPEC.md section 1: "Reorder tasks by drag-and-drop").
// Drag a task up or down the "Tasks" list; when it is dropped on the list, the new order is sent
// to the server and saved. If the drag is cancelled (Escape, or let go outside the list), the task
// goes back where it was and nothing is sent. If the server refuses the order, the page reloads
// to show the saved order (or, if the session ended, the login page).
"use strict";

(function () {
  const list = document.getElementById("tasks");
  if (!list) return; // no open tasks on the page

  const csrfToken = () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  };
  const currentOrder = () => Array.from(list.children, (li) => Number(li.dataset.id));
  let dragged = null;
  let orderBefore = null;
  let placeBefore = null; // the task that came right after the dragged one (null = it was last)
  let dropped = false;

  list.addEventListener("dragstart", (event) => {
    const li = event.target instanceof Element ? event.target.closest("li") : null;
    if (!li || li.parentElement !== list) return;
    dragged = li;
    orderBefore = currentOrder().join(",");
    placeBefore = li.nextElementSibling;
    dropped = false;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", li.dataset.id); // some browsers won't drag without data
  });

  list.addEventListener("dragover", (event) => {
    if (!dragged) return;
    event.preventDefault(); // allow dropping here
    const over = event.target instanceof Element ? event.target.closest("li") : null;
    if (!over || over === dragged || over.parentElement !== list) return;
    // Pointer in the bottom half of a task: move below it; top half: move above it.
    const box = over.getBoundingClientRect();
    const below = event.clientY > box.top + box.height / 2;
    list.insertBefore(dragged, below ? over.nextSibling : over);
  });

  list.addEventListener("drop", (event) => {
    if (!dragged) return;
    event.preventDefault();
    dropped = true;
  });

  list.addEventListener("dragend", () => {
    if (!dragged) return;
    const li = dragged;
    dragged = null;
    if (!dropped) {
      list.insertBefore(li, placeBefore); // cancelled: put the task back
      return;
    }
    const ids = currentOrder();
    if (ids.join(",") === orderBefore) return; // dropped where it started: nothing to save
    fetch("/tasks/reorder", {
      method: "POST",
      // CSRF token from the page (SPEC 7.2 req 17): proves the request came from taskforge itself.
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() },
      body: JSON.stringify({ ids: ids }),
    })
      .then((response) => {
        if (!response.ok) window.location.reload();
      })
      .catch(() => window.location.reload());
  });
})();
