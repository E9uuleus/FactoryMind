<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowUpRight, CalendarDays, ChevronRight, CircleHelp, ClipboardCheck, Database, FlaskConical,
  LoaderCircle, MessageSquare, PanelLeft, Plus, ScanBarcode, Trash2, TrendingDown, X,
} from '@lucide/vue'
import mark from '@/assets/factorymind.svg'
import { isPlayback } from '@/api'
import { useChatStore } from '@/store/chat'
import type { Sample, Scenario, Session } from '@/types/chat'
import QuestionBox from './QuestionBox.vue'
import ReplayControls from './ReplayControls.vue'
import ProductionLine from './ProductionLine.vue'
import RunCard from './RunCard.vue'

const chat = useChatStore()
const samples = [
  { id: 'u1', title: '班次对账', icon: ClipboardCheck, hint: '昨天一班 DM 系列计划多少、完成多少？按设备列出来。' },
  { id: 'u2', title: '减产分析', icon: TrendingDown, hint: '与前一个工作日比，哪台设备减产最多？和告警有关吗？' },
  { id: 'u3', title: '单件追溯', icon: ScanBarcode, hint: '查一条 DM-02 的 NOK 记录，展开这件产品的工序与检测结果。' },
] as const
const narrow = window.matchMedia('(max-width: 800px)')
const collapsed = ref(narrow.matches)
const scroller = ref<HTMLElement>()
const dialogs = ref<HTMLDialogElement>()
const dialogType = ref<'help' | 'delete' | 'scenarios'>('help')
const deleting = ref<Session>()
const empty = computed(() => !chat.messages.length)
const busy = computed(() => chat.isLoadingSessions || chat.isSending)
const disabled = computed(() => !!chat.active || busy.value || !chat.demo)
const replay = computed(() => chat.demo?.mode === 'replay')

function currentTitle(name?: string) {
  return name && name !== '新会话' ? name : '分析工作台'
}

function mediaChange() {
  collapsed.value = narrow.matches
}

function hideNav() {
  if (narrow.matches) collapsed.value = true
}

function showDialog(type: typeof dialogType.value, session?: Session) {
  dialogType.value = type
  deleting.value = session
  hideNav()
  dialogs.value?.showModal()
}

async function choose(id?: string) {
  hideNav()
  if (id) await chat.switchSession(id)
  else await chat.createSession()
}

function launch(id: Sample | Scenario) {
  hideNav()
  dialogs.value?.close()
  void chat.submit({ sample_id: id })
}

function remove() {
  dialogs.value?.close()
  if (deleting.value) void chat.deleteSession(deleting.value.id)
}

watch(() => chat.messages.at(-1)?.run_id, async () => {
  await nextTick()
  const latest = scroller.value?.querySelector<HTMLElement>('.turn:last-child')
  if (latest && scroller.value) {
    scroller.value.scrollTop = scroller.value.scrollTop + latest.getBoundingClientRect().top
      - scroller.value.getBoundingClientRect().top - 12
  } else if (scroller.value) scroller.value.scrollTop = 0
}, { flush: 'post' })

onMounted(() => {
  narrow.addEventListener('change', mediaChange)
  void chat.loadSessions()
})
onBeforeUnmount(() => {
  narrow.removeEventListener('change', mediaChange)
  chat.detach()
})
</script>

<template>
  <div class="workbench" :class="{ collapsed }" @keydown.esc="hideNav">
    <button v-if="!collapsed" class="nav-shade" aria-label="收起会话列表" @click="hideNav"/>
    <aside v-if="!collapsed" class="sidebar" aria-label="会话列表">
      <div class="brand">
        <img :src="mark" width="34" height="34" alt="" />
        <span>FactoryMind</span>
        <button class="icon-btn close-nav" aria-label="关闭侧栏" @click="hideNav"><X /></button>
      </div>
      <button class="new-session" :disabled="busy || !chat.demo" @click="choose()">
        <Plus/> 新建会话
      </button>
      <div class="recent">最近会话</div>
      <nav class="history" aria-label="最近会话">
        <p v-if="!chat.sessions.length && !busy" class="history-empty">暂无会话记录</p>
        <div v-for="item in chat.sessions" :key="item.id" class="history-row"
          :class="{ selected: chat.currentSessionId === item.id }">
          <button class="history-link" :title="item.name" :aria-current="chat.currentSessionId === item.id ? 'page' : undefined"
            :disabled="chat.isSending" @click="choose(item.id)">
            <MessageSquare/><span>{{ item.name }}</span>
          </button>
          <button class="history-delete icon-btn" :aria-label="'删除会话 ' + item.name"
            :disabled="busy" title="删除会话" @click="showDialog('delete', item)"><Trash2 /></button>
        </div>
      </nav>
      <div class="side-tools">
        <button v-if="chat.demo?.scenarios.length" :disabled="disabled" @click="showDialog('scenarios')">
          <FlaskConical/> 异常演示 <ChevronRight/>
        </button>
        <button @click="showDialog('help')"><CircleHelp/> 使用说明 <ChevronRight/></button>
        <div class="source-line">
          <Database/> 合成数据 <span>FM-001</span>
        </div>
      </div>
    </aside>

    <main>
      <header class="topbar">
        <button class="icon-btn" aria-label="切换侧栏" :aria-expanded="!collapsed" @click="collapsed = !collapsed"><PanelLeft/></button>
        <span class="top-divider"/>
        <h1>{{ currentTitle(chat.currentSession?.name) }}</h1>
        <div v-if="chat.demo" class="context">
          <span class="date"><CalendarDays/> <span>演示日期</span> {{ chat.demo.today }}</span>
          <button class="mode" @click="showDialog('help')">
            <i/>{{ isPlayback ? '交互回放' : replay ? '模型回放' : '本机模型' }}
          </button>
        </div>
      </header>
      <div v-if="chat.error" class="service-alert" role="alert">
        <span>{{ chat.error }}</span><button @click="chat.loadSessions">重新加载</button>
        <button v-if="chat.demo" aria-label="关闭提示" @click="chat.error = ''"><X/></button>
      </div>
      <div v-if="!chat.connected" class="service-alert" role="status">正在恢复连接，任务会在后台继续执行。</div>

      <section ref="scroller" class="scroll" :class="{ welcome: empty }" aria-label="分析记录">
        <div v-if="chat.isLoadingSessions" class="loading"><LoaderCircle class="spin"/> 正在读取会话</div>
        <div v-else-if="empty" class="landing page-width">
          <div class="hero">
            <div class="hero-text">
              <div class="hero-label"><span/> 生产分析助手</div>
              <h2>想了解哪项生产情况？</h2>
              <p v-if="isPlayback">选择一个真实运行的回放。<br/>点击结果中的数字，核对原始证据。</p>
              <p v-else>直接提问，或从示例开始。<br/>点击分析结果可查看证据。</p>
            </div>
            <ProductionLine/>
          </div>
          <QuestionBox v-if="!isPlayback" :key="chat.currentSessionId ?? 'start'" @example="launch"/>
          <section class="examples" aria-label="示例问题">
            <button v-for="sample in samples" :key="sample.id" :disabled="disabled"
              :class="['sample', sample.id]" :aria-label="sample.title" @click="launch(sample.id)">
              <span class="sample-top">
                <span class="sample-icon"><component :is="sample.icon"/></span>
                <strong>{{ sample.title }}</strong>
                <ArrowUpRight/>
              </span>
              <span class="sample-hint">{{ sample.hint }}</span>
            </button>
          </section>
          <template v-if="isPlayback">
            <div class="replay-links">
              <button :disabled="disabled" @click="showDialog('scenarios')"><FlaskConical/>模拟查询异常</button>
              <a href="./demo.mp4">演示录像</a>
              <a href="https://github.com/E9uuleus/FactoryMind" target="_blank" rel="noopener noreferrer">源码与本机运行 <ArrowUpRight/></a>
            </div>
            <p class="boundary">FM-001 合成数据 · 浏览器播放已录制的步骤与报告 · 无模型调用</p>
          </template>
          <p v-else class="boundary">基于 FM-001 合成数据{{ replay ? ' · 回放支持示例、同类提问和范围追问' : '' }}</p>
        </div>
        <div v-else class="thread page-width">
          <RunCard v-for="run in chat.messages" :key="run.run_id" :run="run" />
        </div>
      </section>
      <div v-if="!empty" class="composer-foot">
        <ReplayControls v-if="isPlayback" class="page-width" @faults="showDialog('scenarios')"/>
        <QuestionBox v-else :key="chat.currentSessionId ?? 'current'" class="page-width" @example="launch"/>
      </div>
    </main>

    <dialog ref="dialogs" class="modal" aria-labelledby="modal-title" @click.self="dialogs?.close()">
      <div class="modal-body">
        <button class="icon-btn dialog-close" aria-label="关闭对话框" @click="dialogs?.close()"><X/></button>
        <template v-if="dialogType === 'help'">
          <h2 id="modal-title">使用说明</h2>
          <h3>数据与日期</h3>
          <p>仅使用 FM-001 合成数据。演示日期固定为 2026 年 6 月 3 日，“昨天”指 6 月 2 日。可选 6 月 1 日至 3 日，设备为 DM-01 和 DM-02。</p>
          <template v-if="isPlayback">
            <h3>浏览器交互回放</h3>
            <p>这里展示工作台在合成数据上的运行记录。点击班次对账后可以追问哪台减产最多，或从单件追溯进入工序明细。数值、证据及耗时来自录制时的运行，播放速度已调整。</p>
            <p>记录保存在当前标签页，关闭后清除。未发送提问，也没有实时模型费用。要输入自己的问题，请在本机运行完整版。</p>
          </template>
          <template v-else>
          <h3>提问与追问</h3>
          <p>工作日和班次用于生产核算。单件过站按结果自然日查询。先试“昨天一班 DM 系列产量”，再问“换到二班 DM-01”。点击结果中的数值可核对证据。</p>
          <h3>{{ replay ? '模型回放' : '本机模型' }} · {{ chat.demo?.variant === 'auto' ? '按任务自动选择执行方式' : '版本 ' + chat.demo?.variant }}</h3>
          <p>{{ replay ? '回放按预设步骤调用只读工具，支持班次对账、减产分析、单件追溯和范围追问。' : '本机模型在已授权的工具和查询范围内取证。' }}数据由本次查询产生。</p>
          <p>会话归当前浏览器访客所有。删除后无法恢复。连续 {{ chat.demo?.retention_days ?? 7 }} 天未更新的会话将自动清理。</p>
          </template>
        </template>
        <template v-else-if="dialogType === 'delete'">
          <h2 id="modal-title">删除会话？</h2>
          <p>“{{ deleting?.name }}”的消息、报告和证据都将被删除，无法恢复。</p>
          <div class="modal-actions">
            <button class="outlined" @click="dialogs?.close()">取消</button>
            <button class="danger" @click="remove">确认删除</button>
          </div>
        </template>
        <template v-else>
          <h2 id="modal-title">异常演示</h2>
          <p v-if="isPlayback">选择一个已录制的异常。点击“重试”后播放同一问题在正常数据下的结果。</p>
          <p v-else>模拟一次查询异常。点击结果中的“重试”后，将按原条件重新查询正常的合成数据。</p>
          <button class="scenario" :disabled="disabled" @click="launch('alarm-error')">
            <strong>告警查询失败</strong><span>查看已核验的生产结论与缺失的告警证据。</span>
          </button>
          <button v-if="chat.demo?.scenarios.includes('alarm-timeout')" class="scenario"
            :disabled="disabled" @click="launch('alarm-timeout')">
            <strong>告警查询超时</strong><span>查看自动重试耗尽后，哪些生产结论仍然有效。</span>
          </button>
          <button class="scenario" :disabled="disabled" @click="launch('conflict')">
            <strong>明细与合计冲突</strong><span>检查系统如何拦截不一致的报表。</span>
          </button>
        </template>
      </div>
    </dialog>
  </div>
</template>
