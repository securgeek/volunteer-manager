<script setup>
import { computed } from 'vue'
import Checkbox from 'primevue/checkbox'
import Button   from 'primevue/button'

// A "pick several" question (type `multi`, portal/content.py), shared by signup (ApplySignup)
// and editing (ApplyMe) so the two can't drift. A checkbox per option; once `question.max`
// are ticked the rest are disabled. When the question is `ranked`, the ticked ones are also
// listed in order with up/down buttons: buttons rather than drag-and-drop, so it works on a
// phone and from the keyboard. Ticking adds to the bottom of the list, unticking removes.
//
// v-model is the ordered array of option values; every change emits a fresh array. The model
// can arrive as anything a saved draft held, so it's read defensively.

const props = defineProps({
  question:   { type: Object, required: true },
  modelValue: { default: () => [] },
  idPrefix:   { type: String, default: 'mp' },
})
const emit = defineEmits(['update:modelValue'])

const label_of = (v) => props.question.options.find(o => o.value === v)?.label || v
// Only current options, once each: a draft can hold one an organizer has since removed.
const picked = computed(() => {
  const offered = new Set(props.question.options.map(o => o.value))
  return Array.isArray(props.modelValue)
    ? [...new Set(props.modelValue)].filter(v => offered.has(v)) : []
})
const at_max = computed(() => !!props.question.max && picked.value.length >= props.question.max)
const id = (v) => `${props.idPrefix}-${props.question.key}-${v}`

function toggle(value, on) {
  const rest = picked.value.filter(v => v !== value)
  emit('update:modelValue', on ? [...rest, value] : rest)
}

function move(i, d) {
  const j = i + d
  if (j < 0 || j >= picked.value.length) return
  const out = [...picked.value]
  ;[out[i], out[j]] = [out[j], out[i]]
  emit('update:modelValue', out)
}

const ordinal = (n) => {
  const s = { 1: 'st', 2: 'nd', 3: 'rd' }[n % 100 >= 11 && n % 100 <= 13 ? 0 : n % 10] || 'th'
  return `${n}${s}`
}
</script>

<template>
  <div class="multi" role="group" :aria-label="question.label">
    <p v-if="question.max || question.ranked" class="hint">
      <template v-if="question.max">Pick up to {{ question.max }}.</template>
      <template v-else>Pick as many as you like.</template>
      <template v-if="question.ranked"> Then put them in order, first choice at the top.</template>
    </p>

    <div class="choices">
      <div v-for="o in question.options" :key="o.value" class="check">
        <Checkbox :modelValue="picked.includes(o.value)" binary :inputId="id(o.value)"
                  :disabled="at_max && !picked.includes(o.value)"
                  @update:modelValue="on => toggle(o.value, on)" />
        <label :for="id(o.value)">{{ o.label }}</label>
      </div>
    </div>

    <ol v-if="question.ranked && picked.length" class="ranking" aria-label="Your order">
      <li v-for="(v, i) in picked" :key="v">
        <span class="rank">{{ ordinal(i + 1) }}</span>
        <span class="name">{{ label_of(v) }}</span>
        <Button icon="pi pi-arrow-up" text rounded size="small" :disabled="i === 0"
                :aria-label="`Move ${label_of(v)} up`" @click="move(i, -1)" />
        <Button icon="pi pi-arrow-down" text rounded size="small"
                :disabled="i === picked.length - 1"
                :aria-label="`Move ${label_of(v)} down`" @click="move(i, 1)" />
      </li>
    </ol>
  </div>
</template>

<style scoped>
.multi    { display: flex; flex-direction: column; gap: 0.6rem; }
.hint     { margin: 0; font-size: 0.9rem; color: var(--p-text-muted-color); }
.choices  { display: flex; flex-direction: column; gap: 0.5rem; }
.check    { display: flex; gap: 0.5rem; align-items: flex-start; }
.check label { line-height: 1.4; }
.ranking  { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column;
            gap: 0.25rem; max-width: 28rem; }
.ranking li { display: flex; align-items: center; gap: 0.5rem; padding: 0.15rem 0.5rem;
              border: 1px solid var(--p-content-border-color); border-radius: 4px; }
.rank     { font-weight: 600; min-width: 2.5rem; font-size: 0.85rem; }
.name     { flex: 1; min-width: 0; overflow-wrap: anywhere; }
</style>
