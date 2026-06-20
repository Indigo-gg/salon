<template>
  <!-- intent 消息完全隐藏 -->
  <div class="log-message" :class="{'intent-msg': msg.speech_type === 'intent', 'system-notice-msg': msg.speech_type === 'system_notice', 'strategy-msg': msg.speech_type === 'strategy_decision', 'streaming': msg.streaming}">
    <template v-if="msg.speech_type === 'strategy_decision'">
      <!-- 战略家决策：格式化展示 -->
      <div class="log-header">
        <span class="log-name strategist-name">🎯 [战略家]</span>
      </div>
      <div class="strategy-card">
        <div v-if="strategyData.current_question" class="strategy-field">
          <span class="strategy-label">本轮核心问题：</span>
          <span class="strategy-value strategy-question">{{ strategyData.current_question }}</span>
        </div>
        <div v-if="strategyData.anchor_question && !strategyData.current_question" class="strategy-field">
          <span class="strategy-label">锚定问题：</span>
          <span class="strategy-value strategy-question">{{ strategyData.anchor_question }}</span>
        </div>
        <div v-if="strategyData.discussion_intent" class="strategy-field">
          <span class="strategy-label">讨论意图：</span>
          <span class="strategy-badge">{{ intentLabel(strategyData.discussion_intent) }}</span>
        </div>
        <div v-if="strategyData.moderator_notice" class="strategy-field">
          <span class="strategy-label">场控通知：</span>
          <span class="strategy-value">{{ strategyData.moderator_notice }}</span>
        </div>
      </div>
    </template>
    <template v-else-if="msg.speech_type !== 'intent'">
      <div class="log-header">
        <span class="log-name" :class="{'human': msg.agent_id === 'human', 'system': msg.agent_role === 'system'}">
          <span v-if="mode === 'debate' && faction" class="faction-badge" :class="faction === 'affirmative' ? 'faction-aff' : 'faction-neg'">
            {{ faction === 'affirmative' ? '正方' : '反方' }}
          </span>
          [{{ displayName }}]
        </span>
        <div class="header-actions">
          <slot name="header-actions" />
          <button
            v-if="showTts && msg.agent_id !== 'human' && msg.agent_role !== 'system'"
            @click="$emit('tts-toggle')"
            :disabled="ttsLoading"
            class="pixel-btn btn-sm btn-tts"
          >
            <span v-if="ttsLoading">⏳ 生成中...</span>
            <span v-else>{{ ttsPlaying ? '🔊 停止' : '🔈 播放' }}</span>
          </button>
          <button
            v-if="showApprove"
            @click="$emit('approve')"
            :disabled="approved"
            class="pixel-btn btn-sm btn-approve"
            :class="{'btn-approved': approved}"
          >
            {{ approved ? '[已批准]' : '[批准发言]' }}
          </button>
        </div>
      </div>
      <div class="log-text markdown-body" v-html="renderedContent"></div>
      <div v-if="msg.mentions?.length" class="mentions">@{{ resolvedMentions.join(' @') }}</div>
      <!-- 工具调用 metadata（可折叠） -->
      <details v-if="msg.metadata?.tool_calls?.length" class="tool-calls-details">
        <summary class="tool-calls-summary">📎 引用来源（{{ msg.metadata.tool_calls.length }} 次工具调用）</summary>
        <div v-for="(tc, idx) in msg.metadata.tool_calls" :key="idx" class="tool-call-entry">
          <div class="tool-call-header">🔍 {{ tc.tool }}：<code>{{ formatToolInput(tc.input) }}</code></div>
          <div class="tool-call-output">{{ tc.output }}</div>
        </div>
      </details>
      <!-- 策略标签 -->
      <div v-if="msg.metadata?.speech_type_hint" class="strategy-tag">
        {{ speechTypeLabel(msg.metadata.speech_type_hint) }}
        <span v-if="msg.metadata?.rhetorical_intent"> · {{ intentLabel(msg.metadata.rhetorical_intent) }}</span>
      </div>
      <span v-if="msg.streaming" class="streaming-cursor">▍</span>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { marked } from 'marked'
import { useAgentsStore } from '../stores/agents'

const agentsStore = useAgentsStore()

const props = defineProps({
  msg: { type: Object, required: true },
  mode: { type: String, default: 'salon' },
  factions: { type: Object, default: () => ({}) },
  showTts: { type: Boolean, default: true },
  ttsLoading: { type: Boolean, default: false },
  ttsPlaying: { type: Boolean, default: false },
  showApprove: { type: Boolean, default: false },
  approved: { type: Boolean, default: false },
})

defineEmits(['tts-toggle', 'approve'])

const displayName = computed(() => {
  const id = props.msg.agent_id
  const agent = agentsStore.agents.find(a => a.id === id)
  return agent?.name || props.msg.agent_name || id
})

const faction = computed(() => {
  return props.msg.faction || props.factions[props.msg.agent_id] || ''
})

const resolvedMentions = computed(() => {
  return (props.msg.mentions || []).map(idOrName => {
    const agent = agentsStore.agents.find(a => a.id === idOrName)
    return agent ? agent.name : idOrName
  })
})

const renderedContent = computed(() => {
  return marked.parse(props.msg.content || '')
})

const strategyData = computed(() => {
  if (props.msg.speech_type !== 'strategy_decision') return {}
  try {
    return JSON.parse(props.msg.content || '{}')
  } catch {
    return {}
  }
})

function formatToolInput(input) {
  if (!input) return ''
  if (input.queries) return input.queries.join(', ')
  return JSON.stringify(input)
}

function intentLabel(intent) {
  const map = {
    explore: '🔍 探索',
    contend: '⚔️ 交锋',
    deepen: '🔬 深化',
    establish: '🏗️ 立论',
    synthesize: '🔗 综合',
    deconstruct: '🔨 解构',
    invite: '🙋 邀请',
    ground: '🌍 锚定',
    bridge: '🌉 桥接',
    unsettle: '💨 动摇',
    crystallize: '💎 晶化',
  }
  return map[intent] || intent
}

function speechTypeLabel(type) {
  const map = {
    Thesis: '💡 立论',
    Dissent: '⚡ 反驳',
    Extend: '🔗 延展',
    New_Angle: '🔄 新角度',
    Concede: '🤝 让步',
    Ask: '❓ 提问',
    Pass: '⏭️ 跳过',
  }
  return map[type] || type
}
</script>

<style scoped>
.log-message { margin-bottom: 12px; font-size: 16px; line-height: 1.6; display: flex; flex-direction: column; }
.log-header { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 4px; }
.log-name { color: var(--accent-blue); font-weight: bold; }
.log-name.human { color: var(--accent-green); }
.log-name.system { color: var(--text-muted); font-weight: normal; }
.log-text { color: var(--text-primary); }
.mentions { font-size: 11px; color: #888; margin-top: 3px; }

.intent-msg { display: none; }
.system-notice-msg { opacity: 0.6; font-size: 12px; color: var(--text-muted); border-left: 2px dashed var(--text-muted); padding-left: 10px; margin-bottom: 6px; }

.header-actions { display: flex; align-items: center; gap: 6px; }

.btn-tts { padding: 2px 6px; font-size: 12px; }
.btn-approve { font-size: 10px; padding: 2px 6px; background: transparent; color: var(--accent-gold); border-color: var(--accent-gold); }
.btn-approve:hover:not(:disabled) { background: var(--accent-gold); color: #111; }
.btn-approved { color: var(--text-muted); border-color: var(--text-muted); cursor: not-allowed; }

/* 工具调用 metadata */
.tool-calls-details { margin-top: 6px; font-size: 12px; }
.tool-calls-summary { color: var(--text-muted); cursor: pointer; font-size: 11px; user-select: none; }
.tool-calls-summary:hover { color: var(--accent-blue); }
.tool-call-entry { margin-top: 4px; padding: 6px 8px; background: rgba(255,255,255,0.03); border-radius: 4px; border-left: 2px solid var(--text-muted); }
.tool-call-header { color: var(--text-muted); font-size: 11px; margin-bottom: 3px; }
.tool-call-header code { font-size: 10px; background: rgba(255,255,255,0.05); padding: 1px 4px; border-radius: 2px; }
.tool-call-output { color: var(--text-muted); font-size: 11px; line-height: 1.4; white-space: pre-wrap; max-height: 120px; overflow-y: auto; }

/* 流式消息 */
.streaming-cursor { display: inline-block; color: var(--accent-gold); font-weight: bold; animation: blink-cursor 0.8s steps(2) infinite; }
@keyframes blink-cursor { 0% { opacity: 1; } 100% { opacity: 0; } }
.log-message.streaming { border-left: 2px solid var(--accent-gold); padding-left: 10px; }

/* 战略家决策卡片 */
.strategy-msg { border-left: 2px solid var(--accent-gold); padding-left: 10px; margin-bottom: 8px; }
.strategist-name { color: var(--accent-gold) !important; }
.strategy-card { font-size: 13px; line-height: 1.5; }
.strategy-field { margin-bottom: 4px; }
.strategy-label { color: var(--text-muted); font-size: 11px; margin-right: 4px; }
.strategy-value { color: var(--text-primary); }
.strategy-question { font-weight: bold; color: var(--accent-gold); }
.strategy-badge { display: inline-block; font-size: 11px; padding: 1px 6px; border: 1px solid var(--accent-blue); color: var(--accent-blue); background: rgba(100, 149, 237, 0.1); border-radius: 3px; }

/* 发言者策略标签 */
.strategy-tag { font-size: 10px; color: var(--text-muted); margin-top: 3px; opacity: 0.6; }

/* 辩论模式阵营标签 */
.faction-badge {
  display: inline-block; font-size: 10px; padding: 1px 5px;
  border: 1px solid; margin-right: 4px; font-weight: bold; vertical-align: middle;
}
.faction-badge.faction-aff { color: var(--accent-blue); border-color: var(--accent-blue); background: rgba(100, 149, 237, 0.15); }
.faction-badge.faction-neg { color: var(--accent-red); border-color: var(--accent-red); background: rgba(220, 20, 60, 0.15); }

/* Markdown body */
:deep(.markdown-body p) { margin: 0 0 8px 0; }
:deep(.markdown-body p:last-child) { margin-bottom: 0; }
:deep(.markdown-body strong) { color: var(--accent-gold); }
:deep(.markdown-body code) { background: var(--bg-color); padding: 2px 4px; border-radius: 4px; font-family: monospace; }
:deep(.markdown-body pre) { background: var(--bg-color); padding: 8px; border-radius: 4px; overflow-x: auto; margin: 8px 0; }
</style>
