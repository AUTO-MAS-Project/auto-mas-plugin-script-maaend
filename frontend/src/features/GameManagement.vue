<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { DeclarativeGroup } from '@auto-mas/blocks'
import type { DeclarativeHint, PluginPanelContext } from '@auto-mas/host'
import { translate } from '../shared/fields'

const { panel } = defineProps<{ panel: PluginPanelContext }>()
type Option = { label: string; value: string }
const bindingFields = new Set(['game_id', 'device_id'])
const bindingGroup = computed(() => panel.groups.value.some(item => item.name === 'selection') ? 'selection' : 'game')
const binding = computed(() => panel.values.value[bindingGroup.value] ?? {})
const settings = computed(() => panel.values.value.game_settings ?? {})
const inherited = computed(() => binding.value.game_id === '@parent')
const group = (name: string) => panel.groups.value.find(item => item.name === name)?.hints ?? []
const targets = computed(() => group(bindingGroup.value).find(item => item.field === 'game_id')?.options ?? [])
const hasTarget = computed(() => group(bindingGroup.value).some(item => item.field === 'game_id'))
const selected = computed(() => targets.value.find(item => item.value === binding.value.game_id))
const retry = ref(0)

// 只查询已保存目录和本次选中的目标。切换账号或目录后，旧响应不能覆盖新选择。
function useChoices(path: () => string | undefined) {
  const options = shallowRef<Option[]>([])
  const failed = ref(false)
  const loading = ref(false)
  watch([path, panel.configRevision, retry], async ([url], _, cleanup) => {
    let current = true
    cleanup(() => { current = false })
    options.value = []
    failed.value = false
    loading.value = !!url
    if (!url) return
    try {
      const result = await panel.request<{ data: Option[] }>('GET', url)
      if (!current) return
      if (!result.ok || !Array.isArray(result.data?.data)) failed.value = true
      else options.value = result.data.data
    } catch {
      if (current) failed.value = true
    } finally {
      if (current) loading.value = false
    }
  }, { immediate: true })
  return { options, loading, failed }
}

const controllers = useChoices(() =>
  !panel.target.userId && panel.target.scriptId && panel.values.value.info?.path
    ? '/options/controllers?script_id=' + panel.target.scriptId + '&locale=' + encodeURIComponent(panel.locale.value)
    : undefined
)
const devices = useChoices(() => {
  if (inherited.value || !selected.value || selected.value.value === '-') return
  const { scriptId, userId } = panel.target
  return '/editor/devices/' + scriptId + '/' + selected.value.value + (userId ? '?user_id=' + userId : '')
})

const bindingMissing = computed(() => {
  if (!hasTarget.value || inherited.value) return false
  if (binding.value.unavailable_reason) return true
  if (binding.value.game_id === '-') return false
  if (!selected.value) return true
  return !devices.loading.value && binding.value.device_id !== '-'
    && !devices.options.value.some(item => item.value === binding.value.device_id)
})

// 复用现有游戏区块文案，成对写入当前控制器对应的选择字段。
const view: PluginPanelContext = {
  ...panel,
  groups: computed(() => {
    const hints: DeclarativeHint[] = []
    const controls = group('game_settings')
    const controller = controls.find(item => item.field === 'controller_type')
    if (controller) {
      hints.push({
        ...controller, component: 'select', span: 8, options: controllers.options.value,
        editable: controller.editable && !controllers.loading.value && !!controllers.options.value.length,
      })
    }
    for (const hint of group(bindingGroup.value)) {
      if (hint.field === 'game_id') hints.push({ ...hint, span: 8, component: 'select' })
      if (hint.field === 'device_id' && !inherited.value && hasTarget.value) {
        hints.push({ ...hint, span: 8, component: 'select', options: devices.options.value,
          editable: hint.editable && !!selected.value && selected.value.value !== '-' && !devices.loading.value })
      }
    }
    hints.push(...controls.filter(hint => hint.field !== 'controller_type'))
    return hints.length ? [{ name: 'game', hints }] : []
  }),
  values: computed(() => ({
    game: {
      ...settings.value,
      controller_type: controllers.options.value.some(item => item.value === settings.value.controller_type)
        ? settings.value.controller_type : null,
      game_id: selected.value ? binding.value.game_id : null,
      device_id: devices.options.value.some(item => item.value === binding.value.device_id)
        ? binding.value.device_id : null,
    },
  })),
  fieldErrors: computed(() => Object.fromEntries(Object.entries(panel.fieldErrors.value)
    .map(([key, error]) => [key.replace(/^(game_settings|selection)\./, 'game.'), error]))),
  async saveConfig(changes, phase) {
    const updates = changes.map(change => ({
      ...change, group: bindingFields.has(change.field) ? bindingGroup.value : 'game_settings',
    }))
    const target = changes.find(item => item.field === 'game_id')
    if (target && target.value !== binding.value.game_id) {
      updates.push({ group: bindingGroup.value, field: 'device_id', value: '-' })
    }
    const result = await panel.saveConfig(updates, phase)
    if (!result.ok) panel.notify('error', result.message || translate(panel, 'deviceError'))
    else if (changes.some(item => item.field === 'controller_type')) await panel.checkpoint?.()
    return result
  },
}
</script>

<template>
  <div v-if="view.groups.value.length" class="maaend-game">
    <DeclarativeGroup :panel="view" :groups="['game']" />
    <a-alert v-if="controllers.failed.value || devices.failed.value" type="warning" show-icon
      :message="translate(panel, controllers.failed.value ? 'controllerError' : 'deviceError')">
      <template #action>
        <a-button size="small" @click="retry++">{{ translate(panel, 'retry') }}</a-button>
      </template>
    </a-alert>
    <a-alert v-else-if="bindingMissing"
      type="warning" show-icon :message="translate(panel, 'bindingMissing')" />
    <a-alert v-else-if="selected?.value === '-' && hasTarget"
      type="info" show-icon :message="translate(panel, 'chooseGame')" />
  </div>
</template>

<style scoped>
.maaend-game { display: grid; gap: 12px; }
</style>
