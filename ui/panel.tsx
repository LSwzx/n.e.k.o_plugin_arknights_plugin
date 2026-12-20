import {
  ActionButton,
  Alert,
  Card,
  Checkbox,
  DataTable,
  Divider,
  EmptyState,
  Field,
  Grid,
  ImagePreview,
  KeyValue,
  List,
  NumberInput,
  Page,
  Progress,
  RefreshButton,
  Select,
  Stack,
  StatCard,
  StatusBadge,
  Text,
  Tip,
  Toolbar,
  ToolbarGroup,
  useEffect,
  useLocalState,
} from "@neko/plugin-ui"
import type { HostedAction, PluginSurfaceProps, Tone } from "@neko/plugin-ui"

type EngineView = {
  state?: string
  state_label?: string
  state_text?: string
  download_progress?: number | null
  progress_phase?: string | null
  device_connected?: boolean
  device_resolution?: string
  error_code?: string | null
  boot_error?: string | null
}

type ScreenshotView = {
  captured_at?: string
  width?: number
  height?: number
  format?: string
  bytes?: number
  delivery?: string
  url?: string | null
  mime?: string | null
  pushed?: boolean
  summary?: string
}

type StageAnalysisView = {
  updated_at?: string
  stage?: string
  summary?: string
  tips?: string[]
  suggested_entry?: string | null
  ocr_ok?: boolean
  ocr_error_code?: string | null
}

type RoguelikeAdviceView = {
  updated_at?: string
  theme?: string
  operators_count?: number
  hope?: number | null
  layer?: number | null
  advice?: string[]
  summary?: string
}

type MemoryView = {
  last_stage?: string | null
  operators_ready?: boolean
  depot_ready?: boolean
  state?: string
}

type ControlView = {
  control_enabled?: boolean
  fight_enabled?: boolean
  award_enabled?: boolean
  roguelike_enabled?: boolean
  mode?: string
  runtime_ready?: boolean
  session_id?: number | null
  can_submit?: boolean
  block_reason?: string
  award_can_submit?: boolean
  award_block_reason?: string
  roguelike_can_submit?: boolean
  roguelike_block_reason?: string
  limits?: {
    stages?: string[]
    times_max?: number
    medicine_cap?: number
    queue_max_pending?: number
    intent_ttl_s?: number
  }
  award_limits?: {
    options?: string[]
    default_options?: string[]
    intent_ttl_s?: number
  }
  roguelike_limits?: {
    themes?: string[]
    default_theme?: string
    investments_default?: number
    investments_min?: number
    investments_max?: number
    starts_cap?: number
    intent_ttl_s?: number
  }
}

type RoguelikeJobView = {
  job_id?: string
  theme?: string
  mode?: number
  investments_count?: number
  stop_when_investment_full?: boolean
  investment_with_more_score?: boolean
  state?: string
  origin?: string
  run_id?: string
  error_code?: string
  cancel_reason?: string
  started_at?: number
  finished_at?: number
  last_stage?: string
  events?: number
  max_gap_s?: number
}

type RoguelikeRunView = {
  job?: RoguelikeJobView | null
  recent?: RoguelikeJobView[]
  pending_intent?: {
    intent_id?: string
    theme?: string
    mode?: number
    investments_count?: number
    stop_when_investment_full?: boolean
    investment_with_more_score?: boolean
    expires_in_s?: number
  } | null
  recent_intents?: Array<{
    theme?: string
    investments_count?: number
    state?: string
    resolved_reason?: string
    job_id?: string
  }>
}

type AwardJobView = {
  job_id?: string
  options?: string[]
  state?: string
  origin?: string
  run_id?: string
  error_code?: string
  cancel_reason?: string
  started_at?: number
  finished_at?: number
}

type AwardView = {
  job?: AwardJobView | null
  recent?: AwardJobView[]
  pending_intent?: {
    intent_id?: string
    options?: string[]
    expires_in_s?: number
  } | null
  recent_intents?: Array<{
    options?: string[]
    state?: string
    resolved_reason?: string
    job_id?: string
  }>
}

type FightJobView = {
  job_id?: string
  stage?: string
  times?: number
  medicine?: number
  state?: string
  origin?: string
  error_code?: string
  cancel_reason?: string
  battles_done?: number
  medicine_used?: number
  stop_reason?: string
}

type FightEventView = {
  at?: number
  job_id?: string
  phase?: string
  what?: string
  stage?: string
  battles_done?: number
  medicine_used?: number
}

type FightView = {
  queue?: {
    running?: FightJobView | null
    pending?: FightJobView[]
    recent?: FightJobView[]
    max_pending?: number
  }
  task?: {
    active?: boolean
    task_type?: string
    stage?: string
    elapsed_s?: number
    stop_pending?: boolean
    fight?: {
      times_requested?: number
      battles_done?: number
      medicine_used?: number
      sanity_before?: number | null
    } | null
  } | null
  pending_intent?: {
    intent_id?: string
    stage?: string
    times?: number
    medicine?: number
    expires_in_s?: number
  } | null
  events?: FightEventView[]
}

type CompanionDashboardState = {
  service_ready?: boolean
  engine?: EngineView
  last_screenshot?: ScreenshotView | null
  stage_analysis?: StageAnalysisView | null
  roguelike_advice?: RoguelikeAdviceView | null
  memory?: MemoryView
  control?: ControlView
  fight?: FightView
  award?: AwardView
  roguelike_run?: RoguelikeRunView
}

type ArknightsConfigSection = {
  connect_mode?: string
  adb_address?: string
  adb_connect_config?: string
  win32_window_title?: string
  use_env_proxy?: boolean
  max_inline_image_mb?: number
}

function engineTone(state: string | undefined): Tone {
  if (state === "ready" || state === "loaded") return "success"
  if (state === "downloading" || state === "verified" || state === "unpacked") return "info"
  if (state === "failed") return "danger"
  return "warning"
}

function formatSizeKb(bytes: number | undefined): string {
  if (typeof bytes !== "number" || bytes <= 0) return "-"
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function FightControlCard(props: PluginSurfaceProps<CompanionDashboardState>) {
  const { t, state, actions, api } = props
  const control = state?.control || {}
  const fight = state?.fight || {}
  const queue = fight.queue || {}
  const task = fight.task || null
  const pending = fight.pending_intent || null
  const limits = control.limits || {}
  const stages = Array.isArray(limits.stages) ? limits.stages : []

  const [stage, setStage] = useLocalState<string>("fight.stage", "")
  const [times, setTimes] = useLocalState<number>("fight.times", 1)
  const [medicine, setMedicine] = useLocalState<number>("fight.medicine", 0)
  const [actionError, setActionError] = useLocalState<string>("fight.error", "")

  const safeActions = Array.isArray(actions) ? actions : []
  const submitAct = safeActions.find((a: HostedAction) => a.id === "arknights_fight_ui_submit")
  const stopAct = safeActions.find((a: HostedAction) => a.id === "arknights_fight_ui_stop")
  const confirmAct = safeActions.find((a: HostedAction) => a.id === "arknights_fight_confirm")

  const pendingList = Array.isArray(queue.pending) ? queue.pending : []
  const recentList = Array.isArray(queue.recent) ? queue.recent : []
  const eventsList = Array.isArray(fight.events) ? fight.events : []
  const busy = !!queue.running || pendingList.length > 0
  const live = busy || !!pending

  useEffect(() => {
    if (!live || typeof setInterval !== "function") return
    const id = setInterval(() => {
      api.refresh()
    }, 5000)
    return () => clearInterval(id)
  }, [live])

  const blocked: Record<string, string> = {
    control_disabled: t("fight.blocked.control"),
    fight_disabled: t("fight.blocked.fight"),
    win32_unsupported: t("fight.blocked.win32"),
    not_ready: t("fight.blocked.notReady"),
    link_reconnecting: t("fight.blocked.reconnecting"),
  }
  const stateText: Record<string, string> = {
    queued: t("fight.state.queued"),
    running: t("fight.state.running"),
    succeeded: t("fight.state.succeeded"),
    stopped: t("fight.state.stopped"),
    failed: t("fight.state.failed"),
    cancelled: t("fight.state.cancelled"),
  }

  if (!submitAct) {
    return (
      <Card title={t("fight.cardTitle")}>
        <Alert tone="warning" message={t("fight.noActions")} />
      </Card>
    )
  }

  const canSubmit = control.can_submit === true
  const blockMsg = blocked[control.block_reason || ""] || t("fight.blocked.control")

  const runningJob = queue.running || null
  const isFightTask = task?.task_type === "Fight"
  const activeFight = isFightTask ? (task?.fight || null) : null
  const battlesDone = activeFight?.battles_done ?? runningJob?.battles_done ?? 0
  const timesTarget = Math.max(1, activeFight?.times_requested ?? runningJob?.times ?? 1)
  const medUsed = activeFight?.medicine_used ?? runningJob?.medicine_used ?? 0
  const medCap = runningJob?.medicine ?? 0
  const progressPct = Math.min(100, Math.round((100 * battlesDone) / timesTarget))

  const allJobs: FightJobView[] = [
    ...(runningJob ? [runningJob] : []),
    ...pendingList,
    ...recentList,
  ]
  const recentEvents = eventsList.slice(-10).reverse()

  return (
    <Card title={t("fight.cardTitle")}>
      <Stack gap={12}>
        {!canSubmit ? <Alert tone="info" message={blockMsg} /> : null}
        {actionError ? <Alert tone="warning" message={actionError} /> : null}

        {canSubmit ? (
          <Stack gap={10}>
            <Grid cols={3} gap={12}>
              <Field label={t("fight.form.stage")}>
                <Select
                  value={stage}
                  options={stages.map((s) => ({ label: s, value: s }))}
                  onChange={(v) => {
                    setStage(String(v || ""))
                    setActionError("")
                  }}
                />
              </Field>
              <Field label={t("fight.form.times")}>
                <NumberInput
                  value={times}
                  min={1}
                  max={limits.times_max ?? 10}
                  onChange={(v) => setTimes(Number(v || 1))}
                />
              </Field>
              <Field label={t("fight.form.medicine")}>
                <NumberInput
                  value={medicine}
                  min={0}
                  max={limits.medicine_cap ?? 3}
                  onChange={(v) => setMedicine(Number(v || 0))}
                />
              </Field>
            </Grid>
            <KeyValue
              items={[
                {
                  key: "stone",
                  label: t("fight.form.stone"),
                  value: t("fight.form.stoneNever"),
                },
              ]}
            />
            {stage ? (
              <ActionButton
                action={submitAct}
                label={t("fight.form.submit")}
                tone="primary"
                values={{
                  stage,
                  times: Number(times),
                  medicine: Number(medicine),
                  session_id: control.session_id ?? null,
                }}
                confirm={t("fight.confirmSubmit")}
                onError={(e) => setActionError(e?.message || "")}
              />
            ) : (
              <Text>{t("fight.form.pickStage")}</Text>
            )}
          </Stack>
        ) : null}

        {canSubmit && pending && confirmAct && pending.intent_id ? (
          <Stack gap={8}>
            <Divider />
            <Text>{t("fight.pending.title")}</Text>
            <KeyValue
              items={[
                { key: "p_stage", label: t("fight.form.stage"), value: pending.stage || "-" },
                { key: "p_times", label: t("fight.form.times"), value: String(pending.times ?? 1) },
                { key: "p_med", label: t("fight.form.medicine"), value: String(pending.medicine ?? 0) },
                {
                  key: "p_exp",
                  label: t("fight.pending.expires"),
                  value: `${pending.expires_in_s ?? 0}s`,
                },
              ]}
            />
            <Toolbar>
              <ToolbarGroup>
                <ActionButton
                  action={confirmAct}
                  label={t("fight.pending.approve")}
                  tone="primary"
                  args={{ intent_id: pending.intent_id, decision: "approve" }}
                  onError={(e) => setActionError(e?.message || "")}
                />
                <ActionButton
                  action={confirmAct}
                  label={t("fight.pending.reject")}
                  args={{ intent_id: pending.intent_id, decision: "reject" }}
                  onError={(e) => setActionError(e?.message || "")}
                />
              </ToolbarGroup>
            </Toolbar>
          </Stack>
        ) : null}

        <Divider />
        <Text>{t("fight.progress.title")}</Text>
        {runningJob || (isFightTask && task?.active) ? (
          <Stack gap={8}>
            <Progress label={runningJob?.stage || task?.stage || "-"} value={progressPct} />
            {task?.stop_pending ? (
              <StatusBadge tone="warning" label={t("fight.progress.stopping")} />
            ) : null}
            <KeyValue
              items={[
                {
                  key: "battles",
                  label: t("fight.progress.battles"),
                  value: `${battlesDone} / ${timesTarget}`,
                },
                {
                  key: "med",
                  label: t("fight.progress.medicine"),
                  value: `${medUsed} / ${medCap}`,
                },
                {
                  key: "sanity",
                  label: t("fight.progress.sanity"),
                  value:
                    activeFight?.sanity_before !== null && activeFight?.sanity_before !== undefined
                      ? String(activeFight.sanity_before)
                      : "-",
                },
                {
                  key: "elapsed",
                  label: t("fight.progress.elapsed"),
                  value: `${Math.round(task?.elapsed_s ?? 0)}s`,
                },
              ]}
            />
          </Stack>
        ) : (
          <EmptyState title={t("fight.progress.idle")} />
        )}

        {stopAct && busy ? (
          <Stack gap={6}>
            <Toolbar>
              <ToolbarGroup>
                <ActionButton
                  action={stopAct}
                  label={t("fight.stop.all")}
                  tone="danger"
                  args={{ scope: "all" }}
                  confirm={t("fight.stop.confirm")}
                  onError={(e) => setActionError(e?.message || "")}
                />
                <ActionButton
                  action={stopAct}
                  label={t("fight.stop.current")}
                  tone="danger"
                  args={{ scope: "current" }}
                  onError={(e) => setActionError(e?.message || "")}
                />
              </ToolbarGroup>
            </Toolbar>
            <Tip>{t("fight.stop.currentHint")}</Tip>
          </Stack>
        ) : null}

        {allJobs.length > 0 ? (
          <Stack gap={6}>
            <Divider />
            <Text>{t("fight.queue.title")}</Text>
            <DataTable
              columns={[
                { key: "stage", label: t("fight.queue.colStage") },
                { key: "times", label: t("fight.queue.colTimes") },
                { key: "medicine", label: t("fight.queue.colMedicine") },
                { key: "stateLabel", label: t("fight.queue.colState") },
                { key: "origin", label: t("fight.queue.colOrigin") },
              ]}
              rows={allJobs.map((j, idx) => ({
                key: j.job_id || String(idx),
                stage: j.stage || "-",
                times: String(j.times ?? 1),
                medicine: String(j.medicine ?? 0),
                stateLabel: stateText[j.state || ""] || j.state || "-",
                origin: j.origin || "manual",
              }))}
            />
          </Stack>
        ) : null}

        <Divider />
        <Text>{t("fight.events.title")}</Text>
        {recentEvents.length > 0 ? (
          <List
            items={recentEvents.map((ev, idx) => ({
              key: `${ev.job_id || "e"}-${ev.at || idx}-${idx}`,
              text: `${ev.stage || "-"} · ${ev.phase || ""}${ev.what ? ` (${ev.what})` : ""}${
                typeof ev.battles_done === "number" ? ` · ${ev.battles_done}` : ""
              }`,
            }))}
          />
        ) : (
          <Text>{t("fight.events.empty")}</Text>
        )}
      </Stack>
    </Card>
  )
}

function AwardControlCard(props: PluginSurfaceProps<CompanionDashboardState>) {
  const { t, state, actions, api } = props
  const safeState = state || {}
  const control = safeState.control || {}
  const award = safeState.award || {}
  const task = safeState.fight?.task || null
  const limits = control.award_limits || {}
  const allowOptions = Array.isArray(limits.options) && limits.options.length > 0
    ? limits.options
    : ["award", "mail", "orundum", "mining", "specialaccess"]

  const [optAward, setOptAward] = useLocalState<boolean>("award.opt.award", true)
  const [optMail, setOptMail] = useLocalState<boolean>("award.opt.mail", false)
  const [optOrundum, setOptOrundum] = useLocalState<boolean>("award.opt.orundum", false)
  const [optMining, setOptMining] = useLocalState<boolean>("award.opt.mining", false)
  const [optSpecial, setOptSpecial] = useLocalState<boolean>("award.opt.specialaccess", false)
  const [actionError, setActionError] = useLocalState<string>("award.actionError", "")

  const runningJob = award.job || null
  const recentList = Array.isArray(award.recent) ? award.recent : []
  const pendingIntent = award.pending_intent || null
  const isAwardTask = task?.task_type === "Award"
  const isBusy = Boolean(runningJob || (isAwardTask && task?.active) || pendingIntent)

  useEffect(() => {
    if (!isBusy || typeof setInterval !== "function") return
    const timer = setInterval(() => {
      try {
        void api?.refresh?.()
      } catch {
        // ignore polling error
      }
    }, 3000)
    return () => {
      if (typeof clearInterval === "function") clearInterval(timer)
    }
  }, [isBusy])

  const submitAction: HostedAction | undefined = actions?.arknights_award_ui_submit
  const confirmAction: HostedAction | undefined = actions?.arknights_award_confirm
  const stopAction: HostedAction | undefined = actions?.arknights_award_ui_stop

  const blocked: Record<string, string> = {
    control_disabled: t("award.view.blocked.control"),
    award_disabled: t("award.view.blocked.award"),
    win32_unsupported: t("award.view.blocked.win32"),
    not_ready: t("award.view.blocked.notReady"),
    link_reconnecting: t("award.view.blocked.reconnecting"),
    fight_busy: t("award.view.blocked.fightBusy"),
    award_busy: t("award.view.blocked.awardBusy"),
    roguelike_busy: t("award.view.blocked.roguelikeBusy"),
  }
  const stateLabel: Record<string, string> = {
    running: t("fight.state.running"),
    succeeded: t("fight.state.succeeded"),
    stopped: t("fight.state.stopped"),
    failed: t("fight.state.failed"),
    cancelled: t("fight.state.cancelled"),
  }
  const optionLabel = (k: string): string => t(`award.option.${k}`)

  if (!submitAction && !stopAction && !confirmAction) {
    return (
      <Card title={t("award.view.cardTitle")}>
        <Alert tone="warning" message={t("award.noActions")} />
      </Card>
    )
  }

  const canSubmit = control.award_can_submit === true
  const blockMsg = blocked[control.award_block_reason || ""] || t("award.view.blocked.control")

  const optState: Record<string, [boolean, (v: boolean) => void]> = {
    award: [optAward, setOptAward],
    mail: [optMail, setOptMail],
    orundum: [optOrundum, setOptOrundum],
    mining: [optMining, setOptMining],
    specialaccess: [optSpecial, setOptSpecial],
  }
  const anySelected = allowOptions.some((k) => Boolean(optState[k]?.[0]))
  const submitValues: Record<string, unknown> = {
    award: allowOptions.includes("award") ? optAward : false,
    mail: allowOptions.includes("mail") ? optMail : false,
    orundum: allowOptions.includes("orundum") ? optOrundum : false,
    mining: allowOptions.includes("mining") ? optMining : false,
    specialaccess: allowOptions.includes("specialaccess") ? optSpecial : false,
    session_id: control.session_id ?? null,
  }

  const allJobs: AwardJobView[] = [
    ...(runningJob ? [runningJob] : []),
    ...recentList,
  ]

  return (
    <Card title={t("award.view.cardTitle")}>
      <Stack gap={12}>
        {!canSubmit ? <Alert tone="info" message={blockMsg} /> : null}
        {actionError ? <Alert tone="warning" message={actionError} /> : null}

        <Text>{t("award.form.title")}</Text>
        <Grid cols={3} gap={8}>
          {allowOptions.map((key) => {
            const pair = optState[key]
            if (!pair) return null
            return (
              <Checkbox
                key={key}
                label={optionLabel(key)}
                checked={pair[0]}
                onChange={(checked: boolean) => pair[1](checked)}
              />
            )
          })}
        </Grid>

        {!anySelected ? <Tip text={t("award.form.pickOption")} /> : null}

        <Toolbar>
          <ToolbarGroup>
            {submitAction ? (
              <ActionButton
                action={submitAction}
                label={t("award.form.submit")}
                tone="primary"
                disabled={!canSubmit || !anySelected}
                confirm={t("award.confirmSubmit")}
                values={submitValues}
                onError={(err: unknown) => setActionError(String(err || ""))}
                onSuccess={() => setActionError("")}
              />
            ) : null}
            {stopAction ? (
              <ActionButton
                action={stopAction}
                label={t("award.stop.label")}
                tone="danger"
                disabled={!runningJob && !(isAwardTask && task?.active)}
                confirm={t("award.stop.confirm")}
                onError={(err: unknown) => setActionError(String(err || ""))}
                onSuccess={() => setActionError("")}
              />
            ) : null}
          </ToolbarGroup>
        </Toolbar>

        {pendingIntent && pendingIntent.intent_id && confirmAction ? (
          <Stack gap={8}>
            <Divider />
            <Text>{t("award.pending.title")}</Text>
            <KeyValue
              items={[
                {
                  key: "options",
                  label: t("award.view.optionList"),
                  value: (pendingIntent.options || []).map(optionLabel).join(" / ") || "-",
                },
                {
                  key: "expires",
                  label: t("award.pending.expires"),
                  value: `${pendingIntent.expires_in_s ?? 0}s`,
                },
              ]}
            />
            <Toolbar>
              <ToolbarGroup>
                <ActionButton
                  action={confirmAction}
                  label={t("award.pending.approve")}
                  tone="primary"
                  values={{ intent_id: pendingIntent.intent_id, decision: "approve" }}
                  onError={(err: unknown) => setActionError(String(err || ""))}
                  onSuccess={() => setActionError("")}
                />
                <ActionButton
                  action={confirmAction}
                  label={t("award.pending.reject")}
                  tone="default"
                  values={{ intent_id: pendingIntent.intent_id, decision: "reject" }}
                  onError={(err: unknown) => setActionError(String(err || ""))}
                  onSuccess={() => setActionError("")}
                />
              </ToolbarGroup>
            </Toolbar>
          </Stack>
        ) : null}

        <Divider />
        {runningJob || (isAwardTask && task?.active) ? (
          <Stack gap={8}>
            {task?.stop_pending ? (
              <StatusBadge tone="warning" label={t("fight.progress.stopping")} />
            ) : null}
            <KeyValue
              items={[
                {
                  key: "options",
                  label: t("award.view.optionList"),
                  value: (runningJob?.options || []).map(optionLabel).join(" / ") || "-",
                },
                {
                  key: "elapsed",
                  label: t("fight.progress.elapsed"),
                  value:
                    typeof task?.elapsed_s === "number"
                      ? `${Math.round(task.elapsed_s)}s`
                      : "-",
                },
              ]}
            />
          </Stack>
        ) : (
          <Text>{t("award.view.idle")}</Text>
        )}

        <Divider />
        <Text>{t("award.view.recent")}</Text>
        {allJobs.length > 0 ? (
          <DataTable
            columns={[
              { key: "options", label: t("award.view.optionList") },
              { key: "state", label: t("fight.queue.colState") },
              { key: "origin", label: t("fight.queue.colOrigin") },
            ]}
            rows={allJobs.map((j, idx) => ({
              key: j.job_id || `award-${idx}`,
              options: (j.options || []).map(optionLabel).join(" / ") || "-",
              state: stateLabel[j.state || ""] || j.state || "-",
              origin: j.origin || "panel",
            }))}
          />
        ) : (
          <Text>{t("award.view.idle")}</Text>
        )}
      </Stack>
    </Card>
  )
}

function RoguelikeControlCard(props: PluginSurfaceProps<CompanionDashboardState>) {
  const { t, state, actions, api } = props
  const safeState = state || {}
  const control = safeState.control || {}
  const rogue = safeState.roguelike_run || {}
  const task = safeState.fight?.task || null
  const limits = control.roguelike_limits || {}
  const themes = Array.isArray(limits.themes) && limits.themes.length > 0
    ? limits.themes
    : ["Phantom", "Mizuki", "Sami", "Sarkaz", "JieGarden"]
  const invMin = typeof limits.investments_min === "number" ? limits.investments_min : 1
  const invMax = typeof limits.investments_max === "number" ? limits.investments_max : 100
  const invDef = typeof limits.investments_default === "number" ? limits.investments_default : 20

  const [theme, setTheme] = useLocalState<string>("rogue.theme", limits.default_theme || "Phantom")
  const [investments, setInvestments] = useLocalState<number>("rogue.investments", invDef)
  const [stopWhenFull, setStopWhenFull] = useLocalState<boolean>("rogue.stopWhenFull", true)
  const [moreScore, setMoreScore] = useLocalState<boolean>("rogue.moreScore", false)
  const [actionError, setActionError] = useLocalState<string>("rogue.actionError", "")

  const runningJob = rogue.job || null
  const recentList = Array.isArray(rogue.recent) ? rogue.recent : []
  const pendingIntent = rogue.pending_intent || null
  const isRogueTask = task?.task_type === "Roguelike"
  const isBusy = Boolean(runningJob || (isRogueTask && task?.active) || pendingIntent)

  useEffect(() => {
    if (!isBusy || typeof setInterval !== "function") return
    const timer = setInterval(() => {
      try {
        void api?.refresh?.()
      } catch {
        // ignore polling error
      }
    }, 5000)
    return () => {
      if (typeof clearInterval === "function") clearInterval(timer)
    }
  }, [isBusy])

  const submitAction: HostedAction | undefined = actions?.arknights_roguelike_ui_submit
  const confirmAction: HostedAction | undefined = actions?.arknights_roguelike_confirm
  const stopAction: HostedAction | undefined = actions?.arknights_roguelike_ui_stop

  const blocked: Record<string, string> = {
    control_disabled: t("rogue.view.blocked.control"),
    roguelike_disabled: t("rogue.view.blocked.roguelike"),
    win32_unsupported: t("rogue.view.blocked.win32"),
    not_ready: t("rogue.view.blocked.notReady"),
    link_reconnecting: t("rogue.view.blocked.reconnecting"),
    fight_busy: t("rogue.view.blocked.fightBusy"),
    award_busy: t("rogue.view.blocked.awardBusy"),
    roguelike_busy: t("rogue.view.blocked.roguelikeBusy"),
  }
  const stateLabel: Record<string, string> = {
    running: t("fight.state.running"),
    succeeded: t("fight.state.succeeded"),
    stopped: t("fight.state.stopped"),
    failed: t("fight.state.failed"),
    cancelled: t("fight.state.cancelled"),
  }
  const themeLabel = (k: string): string => t(`rogue.view.theme.${k}`)

  if (!submitAction && !stopAction && !confirmAction) {
    return (
      <Card title={t("rogue.view.cardTitle")}>
        <Alert tone="warning" message={t("rogue.noActions")} />
      </Card>
    )
  }

  const canSubmit = control.roguelike_can_submit === true
  const blockMsg = blocked[control.roguelike_block_reason || ""] || t("rogue.view.blocked.control")
  const validTheme = Boolean(theme && themes.includes(theme))
  const submitValues: Record<string, unknown> = {
    theme,
    investments_count: investments,
    stop_when_investment_full: stopWhenFull,
    investment_with_more_score: moreScore,
    session_id: control.session_id ?? null,
  }

  const allJobs: RoguelikeJobView[] = [
    ...(runningJob ? [runningJob] : []),
    ...recentList,
  ]

  return (
    <Card title={t("rogue.view.cardTitle")}>
      <Stack gap={12}>
        <Alert tone="warning" message={t("rogue.warn.inProgressRun")} />
        {!canSubmit ? <Alert tone="info" message={blockMsg} /> : null}
        {actionError ? <Alert tone="warning" message={actionError} /> : null}

        <Text>{t("rogue.form.title")}</Text>
        <Grid cols={2} gap={12}>
          <Field label={t("rogue.form.theme")}>
            <Select
              value={theme}
              options={themes.map((th) => ({ value: th, label: `${themeLabel(th)} (${th})` }))}
              onChange={(val: string) => setTheme(val)}
            />
          </Field>
          <Field label={t("rogue.form.investments")}>
            <NumberInput
              value={investments}
              min={invMin}
              max={invMax}
              onChange={(val: number) => setInvestments(val)}
            />
          </Field>
        </Grid>

        <Grid cols={2} gap={8}>
          <Checkbox
            label={t("rogue.form.stopWhenFull")}
            checked={stopWhenFull}
            onChange={(checked: boolean) => setStopWhenFull(checked)}
          />
          <Checkbox
            label={t("rogue.form.moreScore")}
            checked={moreScore}
            onChange={(checked: boolean) => setMoreScore(checked)}
          />
        </Grid>

        <Tip text={t("rogue.view.estimateNote")} />
        {!validTheme ? <Tip text={t("rogue.form.pickTheme")} /> : null}

        <Toolbar>
          <ToolbarGroup>
            {submitAction ? (
              <ActionButton
                action={submitAction}
                label={t("rogue.form.submit")}
                tone="primary"
                disabled={!canSubmit || !validTheme}
                confirm={t("rogue.confirmSubmit")}
                values={submitValues}
                onError={(err: unknown) => setActionError(String(err || ""))}
                onSuccess={() => setActionError("")}
              />
            ) : null}
            {stopAction ? (
              <ActionButton
                action={stopAction}
                label={t("rogue.stop.label")}
                tone="danger"
                disabled={!runningJob && !(isRogueTask && task?.active)}
                confirm={t("rogue.stop.confirm")}
                onError={(err: unknown) => setActionError(String(err || ""))}
                onSuccess={() => setActionError("")}
              />
            ) : null}
          </ToolbarGroup>
        </Toolbar>

        {pendingIntent && pendingIntent.intent_id && confirmAction ? (
          <Stack gap={8}>
            <Divider />
            <Text>{t("rogue.pending.title")}</Text>
            <KeyValue
              items={[
                {
                  key: "theme",
                  label: t("rogue.form.theme"),
                  value: pendingIntent.theme ? themeLabel(pendingIntent.theme) : "-",
                },
                {
                  key: "investments",
                  label: t("rogue.view.limits"),
                  value: String(pendingIntent.investments_count ?? invDef),
                },
                {
                  key: "expires",
                  label: t("rogue.pending.expires"),
                  value: `${pendingIntent.expires_in_s ?? 0}s`,
                },
              ]}
            />
            <Toolbar>
              <ToolbarGroup>
                <ActionButton
                  action={confirmAction}
                  label={t("rogue.pending.approve")}
                  tone="primary"
                  values={{ intent_id: pendingIntent.intent_id, decision: "approve" }}
                  onError={(err: unknown) => setActionError(String(err || ""))}
                  onSuccess={() => setActionError("")}
                />
                <ActionButton
                  action={confirmAction}
                  label={t("rogue.pending.reject")}
                  tone="default"
                  values={{ intent_id: pendingIntent.intent_id, decision: "reject" }}
                  onError={(err: unknown) => setActionError(String(err || ""))}
                  onSuccess={() => setActionError("")}
                />
              </ToolbarGroup>
            </Toolbar>
          </Stack>
        ) : null}

        <Divider />
        {runningJob || (isRogueTask && task?.active) ? (
          <Stack gap={8}>
            {task?.stop_pending ? (
              <StatusBadge tone="warning" label={t("fight.progress.stopping")} />
            ) : null}
            <KeyValue
              items={[
                {
                  key: "theme",
                  label: t("rogue.form.theme"),
                  value: runningJob?.theme ? themeLabel(runningJob.theme) : "-",
                },
                {
                  key: "stage",
                  label: t("rogue.view.running"),
                  value: runningJob?.last_stage || task?.stage || "-",
                },
                {
                  key: "elapsed",
                  label: t("rogue.view.elapsed"),
                  value:
                    typeof task?.elapsed_s === "number"
                      ? `${Math.round(task.elapsed_s)}s`
                      : "-",
                },
              ]}
            />
          </Stack>
        ) : (
          <Text>{t("rogue.view.idle")}</Text>
        )}

        <Divider />
        <Text>{t("rogue.view.recent")}</Text>
        {allJobs.length > 0 ? (
          <DataTable
            columns={[
              { key: "theme", label: t("rogue.form.theme") },
              { key: "investments", label: t("rogue.view.limits") },
              { key: "state", label: t("fight.queue.colState") },
              { key: "origin", label: t("fight.queue.colOrigin") },
            ]}
            rows={allJobs.map((j, idx) => ({
              key: j.job_id || `rogue-${idx}`,
              theme: j.theme ? themeLabel(j.theme) : "-",
              investments: String(j.investments_count ?? "-"),
              state: stateLabel[j.state || ""] || j.state || "-",
              origin: j.origin || "panel",
            }))}
          />
        ) : (
          <Text>{t("rogue.view.idle")}</Text>
        )}
      </Stack>
    </Card>
  )
}

export default function CompanionPanel(props: PluginSurfaceProps<CompanionDashboardState>) {
  const { t, state, config } = props
  const safeState = state || {}
  const engine = safeState.engine || {}
  const screenshot = safeState.last_screenshot || null
  const stage = safeState.stage_analysis || null
  const roguelike = safeState.roguelike_advice || null
  const memory = safeState.memory || {}
  const control = safeState.control || {}

  const rawConfig = (config?.value || {}) as { arknights?: ArknightsConfigSection }
  const arknightsCfg = rawConfig.arknights || {}

  const stateLabel = engine.state_label || engine.state || "-"
  const deviceLabel = engine.device_connected
    ? (engine.device_resolution
        ? `${t("overview.deviceConnected")} (${engine.device_resolution})`
        : t("overview.deviceConnected"))
    : t("overview.deviceDisconnected")

  const progress =
    typeof engine.download_progress === "number" &&
    engine.download_progress >= 0 &&
    engine.download_progress < 100
      ? engine.download_progress
      : null

  const deliveryLabel =
    screenshot?.delivery === "upload"
      ? t("screenshot.deliveryUpload")
      : screenshot?.delivery === "inline"
        ? t("screenshot.deliveryInline")
        : t("screenshot.deliverySaved")

  const stageTips = Array.isArray(stage?.tips) ? stage.tips : []
  const roguelikeTips = Array.isArray(roguelike?.advice) ? roguelike.advice : []

  return (
    <Page title={t("panel.title")} subtitle={t("panel.subtitle")}>
      <Stack gap={16}>
        <Toolbar>
          <ToolbarGroup>
            <StatusBadge tone={engineTone(engine.state)} label={stateLabel} />
            <StatusBadge
              tone={engine.device_connected ? "success" : "default"}
              label={deviceLabel}
            />
          </ToolbarGroup>
          <ToolbarGroup>
            <RefreshButton label={t("actions.refresh")} tone="primary" />
          </ToolbarGroup>
        </Toolbar>

        <Card title={t("overview.cardTitle")}>
          <Stack gap={12}>
            <Grid cols={4} gap={12}>
              <StatCard label={t("overview.engineState")} value={stateLabel} />
              <StatCard label={t("overview.device")} value={deviceLabel} />
              <StatCard label={t("overview.lastStage")} value={memory.last_stage || "-"} />
              <StatCard
                label={t("overview.mode")}
                value={control.control_enabled ? t("overview.modeControl") : t("overview.modeReadonly")}
              />
            </Grid>

            {engine.state_text ? <Text>{engine.state_text}</Text> : null}

            {safeState.service_ready === false ? (
              <Alert tone="info" message={t("overview.serviceNotReady")} />
            ) : null}

            {progress !== null ? (
              <Progress label={t("overview.downloadProgress")} value={progress} />
            ) : null}

            {engine.error_code ? (
              <Alert
                tone="warning"
                message={t("overview.lastError", { code: engine.error_code })}
              />
            ) : null}

            {engine.boot_error ? (
              <Alert
                tone="danger"
                message={t("overview.bootError", { error: engine.boot_error })}
              />
            ) : null}
          </Stack>
        </Card>

        <FightControlCard {...props} />
        <AwardControlCard {...props} />
        <RoguelikeControlCard {...props} />

        <Card title={t("screenshot.cardTitle")}>
          {screenshot ? (
            <Stack gap={12}>
              {screenshot.url ? (
                <ImagePreview
                  src={screenshot.url}
                  label={t("screenshot.preview")}
                  caption={screenshot.summary}
                  alt={t("screenshot.preview")}
                />
              ) : (
                <Alert tone="info" message={t("screenshot.inlineHint")} />
              )}
              <KeyValue
                items={[
                  {
                    key: "captured_at",
                    label: t("screenshot.capturedAt"),
                    value: screenshot.captured_at || "-",
                  },
                  {
                    key: "resolution",
                    label: t("screenshot.resolution"),
                    value:
                      screenshot.width && screenshot.height
                        ? `${screenshot.width} × ${screenshot.height}`
                        : "-",
                  },
                  {
                    key: "size",
                    label: t("screenshot.size"),
                    value: formatSizeKb(screenshot.bytes),
                  },
                  {
                    key: "delivery",
                    label: t("screenshot.delivery"),
                    value: deliveryLabel,
                  },
                  {
                    key: "summary",
                    label: t("screenshot.summary"),
                    value: screenshot.summary || "-",
                  },
                ]}
              />
            </Stack>
          ) : (
            <EmptyState
              title={t("screenshot.emptyTitle")}
              description={t("screenshot.emptyDesc")}
            />
          )}
        </Card>

        <Grid cols={2} gap={16}>
          <Card title={t("stage.cardTitle")}>
            {stage ? (
              <Stack gap={12}>
                <KeyValue
                  items={[
                    { key: "stage", label: t("stage.code"), value: stage.stage || "-" },
                    {
                      key: "updated_at",
                      label: t("stage.updatedAt"),
                      value: stage.updated_at || "-",
                    },
                    { key: "summary", label: t("stage.summary"), value: stage.summary || "-" },
                  ]}
                />
                {stageTips.length > 0 ? (
                  <List items={stageTips} render={(tip) => <Text>{tip}</Text>} />
                ) : null}
              </Stack>
            ) : (
              <EmptyState title={t("stage.emptyTitle")} description={t("stage.emptyDesc")} />
            )}
          </Card>

          <Card title={t("roguelike.cardTitle")}>
            {roguelike ? (
              <Stack gap={12}>
                <KeyValue
                  items={[
                    {
                      key: "theme",
                      label: t("roguelike.theme"),
                      value: roguelike.theme || t("roguelike.themeUnknown"),
                    },
                    {
                      key: "operators",
                      label: t("roguelike.operators"),
                      value: String(roguelike.operators_count ?? 0),
                    },
                    {
                      key: "hope",
                      label: t("roguelike.hope"),
                      value: roguelike.hope === null || roguelike.hope === undefined ? "-" : String(roguelike.hope),
                    },
                    {
                      key: "layer",
                      label: t("roguelike.layer"),
                      value: roguelike.layer === null || roguelike.layer === undefined ? "-" : String(roguelike.layer),
                    },
                    {
                      key: "updated_at",
                      label: t("roguelike.updatedAt"),
                      value: roguelike.updated_at || "-",
                    },
                  ]}
                />
                {roguelikeTips.length > 0 ? (
                  <List items={roguelikeTips} render={(tip) => <Text>{tip}</Text>} />
                ) : null}
              </Stack>
            ) : (
              <EmptyState
                title={t("roguelike.emptyTitle")}
                description={t("roguelike.emptyDesc")}
              />
            )}
          </Card>
        </Grid>

        <Card title={t("memory.cardTitle")}>
          <Stack gap={12}>
            <KeyValue
              items={[
                {
                  key: "last_stage",
                  label: t("memory.lastStage"),
                  value: memory.last_stage || t("memory.none"),
                },
                {
                  key: "operators_cache",
                  label: t("memory.operatorsCache"),
                  value: memory.operators_ready ? t("memory.ready") : t("memory.notWired"),
                },
                {
                  key: "depot_cache",
                  label: t("memory.depotCache"),
                  value: memory.depot_ready ? t("memory.ready") : t("memory.notWired"),
                },
              ]}
            />
            <Divider />
            <KeyValue
              items={[
                {
                  key: "connect_mode",
                  label: t("config.connectMode"),
                  value:
                    arknightsCfg.connect_mode === "win32"
                      ? t("config.connectModeWin32")
                      : t("config.connectModeAdb"),
                },
                ...(arknightsCfg.connect_mode === "win32"
                  ? [
                      {
                        key: "win32_window_title",
                        label: t("config.win32WindowTitle"),
                        value: arknightsCfg.win32_window_title || "明日方舟",
                      },
                    ]
                  : [
                      {
                        key: "adb_address",
                        label: t("config.adbAddress"),
                        value: arknightsCfg.adb_address || t("config.adbAddressUnset"),
                      },
                      {
                        key: "adb_connect_config",
                        label: t("config.connectProfile"),
                        value: arknightsCfg.adb_connect_config || "General",
                      },
                    ]),
                {
                  key: "use_env_proxy",
                  label: t("config.useEnvProxy"),
                  value:
                    arknightsCfg.use_env_proxy === false
                      ? t("config.disabled")
                      : t("config.enabled"),
                },
                {
                  key: "max_inline_image_mb",
                  label: t("config.inlineLimit"),
                  value: `${arknightsCfg.max_inline_image_mb ?? 2} MB`,
                },
              ]}
            />
            <Tip>{t("footer.readonlyTip")}</Tip>
          </Stack>
        </Card>
      </Stack>
    </Page>
  )
}
