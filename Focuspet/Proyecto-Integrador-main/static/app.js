/**
 * Cliente muy simple: pinta IA en calendario y lista, muestra organización.
 */

/**
 * Obtiene datos del endpoint de pronóstico y pinta el calendario + notas por tarea.
 * El valor de "Semana próx." del header lo renderiza el servidor en base.html;
 * aquí ya no se sobrescribe.
 */
async function refrescarForecast() {
  document.querySelectorAll("[data-task-id]").forEach((p) => {
    p.textContent = "Analizando riesgo…";
    p.className = "hint-riesgo hint-neutro";
  });

  try {
    const res = await fetch("/api/forecast");
    const data = await res.json();

    data.dias.forEach((dia) => {
      const cel = document.querySelector(`td.celdia[data-date="${dia.fecha}"]`);
      if (!cel) return;

      cel.classList.remove("cal-rojo", "cal-amarillo", "cal-verde");

      // Sólo coloreamos el día si tiene al menos una tarea pendiente (no
      // completada). Días vacíos o con todas las tareas terminadas se quedan
      // neutros aunque el forecast prediga carga: evita el falso amarillo
      // sobre celdas que en realidad no tienen trabajo planificado.
      const tienePendientes = !!cel.querySelector(".mini-tasks li:not(.ok)");
      if (tienePendientes) {
        if (dia.color_carga === "rojo") cel.classList.add("cal-rojo");
        else if (dia.color_carga === "amarillo") cel.classList.add("cal-amarillo");
        else cel.classList.add("cal-verde");
      }

      const h = cel.querySelector(".carga-mini");
      if (h) h.textContent = tienePendientes && dia.carga_0_10 > 0 ? `${dia.carga_0_10}` : "";
    });

    const mapTask = {};
    (data.riesgos || []).forEach((r) => {
      mapTask[r.task_id] = r;
    });

    document.querySelectorAll("[data-task-id]").forEach((p) => {
      const tid = Number(p.getAttribute("data-task-id"));
      const rr = mapTask[tid];
      if (!rr) {
        p.textContent = "";
        p.className = "hint-riesgo";
        return;
      }
      p.textContent = rr.explicacion
        || (rr.color === "rojo"
          ? "⚠ Riesgo alto de acumular carga ese día."
          : rr.color === "amarillo"
            ? "~ Riesgo medio: distribuye mejor el trabajo."
            : "✔ Carga alineada ese día.");
      p.className = `hint-riesgo hint-${rr.color}`;
    });
  } catch (_) {
    document.querySelectorAll("[data-task-id]").forEach((p) => {
      p.textContent = "Sin datos de riesgo";
      p.className = "hint-riesgo hint-neutro";
    });
  }
}

/**
 * Solicita una redistribución sugerida y renderiza resultado en `#organizer-panel`.
 */
async function ejecutarOrganizador() {
  const panel = document.getElementById("organizer-panel");
  const btn = document.getElementById("btn-organizar");
  if (!panel || !btn) return;

  btn.disabled = true;
  btn.textContent = "…Calculando";

  try {
    const data = await (await fetch("/api/organizar")).json();

    panel.classList.remove("hidden");
    if (!data.plan || !data.plan.length) {
      panel.innerHTML = `<p class="org-mensaje">${data.mensaje || "Sin cambios"}</p>`;
      btn.disabled = false;
      btn.textContent = "Organizar mis tareas";
      return;
    }

    const ajustes = data.ajustes_estudio || [];
    panel.innerHTML = `
      <h3 class="org-titulo">Plan sugerido por IA</h3>
      <p class="org-mensaje">${data.mensaje} <em class="org-aviso">Sugerencia de momento óptimo — no modifica fechas límite fijas.</em></p>
      <div class="org-lista">
        ${data.plan.map((paso) => {
          const movida = paso.fecha_anterior !== paso.fecha_trabajo_sugerida;
          return `<div class="org-item ${movida ? "org-movida" : "org-igual"}">
            <span class="org-nombre">${paso.nombre}</span>
            <span class="org-meta">${paso.duracion_minutos} min · dif. ${paso.dificultad}${paso.fecha_limite ? ` · límite ${paso.fecha_limite}` : ""}</span>
            <span class="org-reasignacion">
              ${movida
                ? `<code class="org-fecha-antes">${paso.fecha_anterior}</code>
                   <span class="org-arrow">→</span>
                   <code class="org-fecha-nueva">${paso.fecha_trabajo_sugerida}</code>`
                : `<code>${paso.fecha_trabajo_sugerida}</code>
                   <span class="org-sin-cambio">sin cambio</span>`}
            </span>
            ${paso.motivo ? `<span class="org-motivo">${paso.motivo}</span>` : ""}
          </div>`;
        }).join("")}
      </div>
      ${ajustes.length ? `
      <h4 class="org-titulo-sub">📚 Ajustes al plan de estudio</h4>
      <div class="org-lista">
        ${ajustes.map((adj) => {
          const delta = adj.minutos_despues - adj.minutos_antes;
          const sign = delta > 0 ? "+" : "";
          return `<div class="org-item org-ajuste">
            <span class="org-nombre">📚 ${adj.fecha}</span>
            <span class="org-meta">${sign}${delta} min · plan #${adj.plan_id}</span>
            <span class="org-reasignacion">
              <code class="org-fecha-antes">${adj.minutos_antes} min</code>
              <span class="org-arrow">→</span>
              <code class="org-fecha-nueva">${adj.minutos_despues} min</code>
            </span>
          </div>`;
        }).join("")}
      </div>` : ""}
      <button class="org-btn-aplicar" id="btn-aplicar-plan">Aplicar plan</button>
      <p class="org-status" id="org-status"></p>`;

    panel.scrollIntoView({ behavior: "smooth" });

    document.getElementById("btn-aplicar-plan").addEventListener("click", async () => {
      const btnAplicar = document.getElementById("btn-aplicar-plan");
      const status = document.getElementById("org-status");
      btnAplicar.disabled = true;
      btnAplicar.textContent = "Aplicando…";
      try {
        const res = await fetch("/api/organizar/aplicar", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            plan: data.plan.map((p) => ({
              task_id: p.task_id,
              fecha_trabajo_sugerida: p.fecha_trabajo_sugerida,
            })),
            ajustes_estudio: ajustes,
          }),
        });
        const result = await res.json();
        if (result.ok) {
          status.textContent = `✔ ${result.updated} tarea${result.updated !== 1 ? "s" : ""} actualizadas. Recargando…`;
          status.className = "org-status ok";
          setTimeout(() => location.reload(), 1400);
        } else {
          throw new Error("respuesta inesperada");
        }
      } catch (_) {
        status.textContent = "Error al aplicar el plan. Inténtalo de nuevo.";
        status.className = "org-status err";
        btnAplicar.disabled = false;
        btnAplicar.textContent = "Aplicar plan";
      }
    });
  } catch (_) {
    panel.classList.remove("hidden");
    panel.innerHTML = "<p class='org-mensaje'>Error al organizar.</p>";
  }

  btn.disabled = false;
  btn.textContent = "Organizar mis tareas";
}

document.addEventListener("DOMContentLoaded", () => {
  refrescarForecast();
  document.getElementById("btn-organizar")?.addEventListener("click", ejecutarOrganizador);

  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".btn-editar");
    if (!btn) return;
    const form = document.getElementById(btn.dataset.target);
    if (!form) return;
    const isOpen = !form.classList.contains("oculto");
    form.classList.toggle("oculto", isOpen);
    btn.textContent = isOpen ? "Editar" : "Cancelar";
  });
});
