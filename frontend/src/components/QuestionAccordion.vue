<script setup>
import { ref, computed } from 'vue'
import Accordion        from 'primevue/accordion'
import AccordionPanel   from 'primevue/accordionpanel'
import AccordionHeader  from 'primevue/accordionheader'
import AccordionContent from 'primevue/accordioncontent'
import Button      from 'primevue/button'
import Checkbox    from 'primevue/checkbox'
import InputText   from 'primevue/inputtext'
import RadioButton from 'primevue/radiobutton'
import Select      from 'primevue/select'
import Textarea    from 'primevue/textarea'
import MultiPick   from './MultiPick.vue'
import { multi_text, signup_answers } from '../lib/portal_rules.js'

// One signup step as an accordion (ApplySignup steps 2 and 3): the step's own panels first
// (`lead`: on step 2, the two shifts and "Also available"), then its questions. My info's
// edit form stays a flat list on purpose: it's short, and people go there to change one thing.
//
// Each header has a title, the answer once given, and a badge (Required, Optional, Done).
// Opened, a panel shows its extra text (`help`, no heading of its own), its content, its
// problem once the page shows problems, and Next question. One is open at a time; the step
// opens on the first that still needs an answer. A question's tick box says only
// "I understand" / "Yes", because the header already carries the question.
//
//   fields  — the step's questions; v-model:answers is the whole answers object, and every
//             change emits a fresh copy.
//   problem — the page's own check for one question ('' when fine), so the rules stay there.
//   lead    — panels before the questions, each {key, title, help?, summary, done, required,
//             problem?}, whose content is the slot of the same name. Keys start with "_",
//             which no question key can (portal content.py `_KEY`).
// The parent remounts this per step (:key), so each step opens on its own first panel.

const props = defineProps({
  fields:       { type: Array, required: true },
  answers:      { type: Object, required: true },
  problem:      { type: Function, required: true },
  lead:         { type: Array, default: () => [] },
  showProblems: { type: Boolean, default: false },
  idPrefix:     { type: String, default: 'su' },
})
const emit = defineEmits(['update:answers'])

const set = (key, value) => emit('update:answers', { ...props.answers, [key]: value })
const id  = (f, suffix = '') => `${props.idPrefix}-${f.key}${suffix ? '-' + suffix : ''}`

// ── a question's state ─────────────────────────────────────────────────────
// Has an answer that passes the page's check. An unticked checkbox counts once it's been
// touched (false is a real answer); until then it's just optional.
function field_done(f) {
  const v = props.answers[f.key]
  if (props.problem(f)) return false
  if (f.type === 'ack') return v === true
  if (f.type === 'check') return typeof v === 'boolean'
  if (f.type === 'multi') return !!signup_answers([f], props.answers)[f.key]
  if (f.type === 'text') return !!(v || '').trim()
  return !!v
}
// The answer in words, under the title.
function field_summary(f) {
  const v = props.answers[f.key]
  if (f.type === 'ack') return v === true ? 'Agreed' : ''
  if (f.type === 'check') return typeof v === 'boolean' ? (v ? 'Yes' : 'No') : ''
  if (f.type === 'multi') return multi_text(f, signup_answers([f], props.answers)[f.key])
  if (f.type === 'text') {
    const t = (v || '').trim()
    return t.length > 60 ? `${t.slice(0, 57)}…` : t
  }
  const opt = f.options?.find(o => o.value === v)
  if (!opt) return ''
  const detail = opt.detail && (props.answers[opt.detail.key] || '').trim()
  return opt.label + (detail ? ` — ${detail}` : '')
}

// ── panels: the lead ones, then one per question, in one shape ─────────────
const items = computed(() => [
  ...props.lead.map(p => ({ key: p.key, title: p.title, help: p.help, required: p.required,
                            summary: p.summary || '', done: !!p.done, problem: p.problem || '',
                            lead: true, wants: p.required })),
  ...props.fields.map(f => ({ key: f.key, title: f.label, help: f.help, required: f.required,
                              summary: field_summary(f), done: field_done(f),
                              problem: props.problem(f), f,
                              // A checkbox is worth a visit even though it's optional.
                              wants: f.required || f.type === 'check' })),
])
function badge(item) {
  if (item.done) return { text: 'Done', cls: 'done' }
  return item.required ? { text: 'Required', cls: 'req' } : { text: 'Optional', cls: 'opt' }
}

const first_open = items.value.find(x => !x.done) || items.value[0]
const open = ref(first_open ? first_open.key : null)

// The next panel still needing an answer, else simply the next; past the last, close.
function next_panel(i) {
  const after = items.value.slice(i + 1)
  const target = after.find(x => !x.done && x.wants) || after[0]
  open.value = target ? target.key : null
}

// For the page: open the panel with a problem when Next is pressed.
function open_question(key) { open.value = key }
defineExpose({ open_question })
</script>

<template>
  <Accordion :value="open" class="qa" @update:value="v => open = v">
    <AccordionPanel v-for="(item, i) in items" :key="item.key" :value="item.key">
      <AccordionHeader>
        <span class="qa-head">
          <span class="qa-text">
            <span class="qa-title">{{ item.title }}</span>
            <span v-if="item.summary" class="qa-sum">{{ item.summary }}</span>
          </span>
          <span :class="['qa-badge', badge(item).cls]">{{ badge(item).text }}</span>
        </span>
      </AccordionHeader>
      <AccordionContent>
        <div class="qa-body">
          <p v-if="item.help" class="qa-help">{{ item.help }}</p>

          <!-- A lead panel's content is the page's own. -->
          <div v-if="item.lead" class="qa-slot"><slot :name="item.key" /></div>

          <template v-else>
            <div v-if="item.f.type === 'ack' || item.f.type === 'check'" class="check">
              <Checkbox :modelValue="answers[item.key] === true" :inputId="id(item.f)" binary
                        @update:modelValue="v => set(item.key, v)" />
              <label :for="id(item.f)">{{ item.f.type === 'ack' ? 'I understand' : 'Yes' }}</label>
            </div>

            <div v-else-if="item.f.type === 'choice'" class="choices" role="radiogroup"
                 :aria-label="item.title">
              <div v-for="o in item.f.options" :key="o.value">
                <div class="check">
                  <RadioButton :modelValue="answers[item.key]" :inputId="id(item.f, o.value)"
                               :name="id(item.f)" :value="o.value"
                               @update:modelValue="v => set(item.key, v)" />
                  <label :for="id(item.f, o.value)">{{ o.label }}</label>
                </div>
                <InputText v-if="o.detail && answers[item.key] === o.value"
                           :modelValue="answers[o.detail.key] || ''" :placeholder="o.detail.label"
                           :aria-label="o.detail.label" :maxlength="o.detail.max" class="detail"
                           @update:modelValue="v => set(o.detail.key, v)" />
              </div>
            </div>

            <MultiPick v-else-if="item.f.type === 'multi'" :modelValue="answers[item.key]"
                       :question="item.f" :id-prefix="idPrefix"
                       @update:modelValue="v => set(item.key, v)" />

            <Select v-else-if="item.f.type === 'select'" :modelValue="answers[item.key]"
                    :inputId="id(item.f)" :options="item.f.options" optionLabel="label"
                    optionValue="value" placeholder="Choose…" :aria-label="item.title"
                    class="qa-select" @update:modelValue="v => set(item.key, v)" />

            <Textarea v-else-if="item.f.type === 'text'" :modelValue="answers[item.key] || ''"
                      :id="id(item.f)" :maxlength="item.f.max" rows="2" autoResize
                      :aria-label="item.title" @update:modelValue="v => set(item.key, v)" />
          </template>

          <small v-if="showProblems && item.problem" class="problem">{{ item.problem }}</small>

          <div class="qa-actions">
            <Button :label="i === items.length - 1 ? 'Done' : 'Next question'"
                    severity="secondary" size="small" @click="next_panel(i)" />
          </div>
        </div>
      </AccordionContent>
    </AccordionPanel>
  </Accordion>
</template>

<style scoped>
/* The mockup's look, from the portal theme's tokens: white panels with grey rules between
   them, a light blue header on the open one, the title in the heading face. */
.qa { border: 1px solid var(--p-content-border-color); border-radius: 3px; overflow: hidden;
      background: #fff; margin: 1rem 0; }
.qa :deep(.p-accordionpanel)            { border-width: 0 0 1px; }
.qa :deep(.p-accordionpanel:last-child) { border-bottom: 0; }
.qa :deep(.p-accordionheader) { padding: 0.8rem 0.9rem; gap: 0.6rem; align-items: flex-start;
                                background: #fff; color: var(--bsc-heading, inherit); }
.qa :deep(.p-accordionpanel-active > .p-accordionheader) { background: var(--p-primary-50); }
.qa :deep(.p-accordionheader-toggle-icon) { margin-top: 0.3rem; color: var(--p-primary-color); }
.qa :deep(.p-accordioncontent-content) { padding: 0.5rem 0.9rem 0.95rem; background: #fff; }
/* The shift picker's day headings start each panel: no gap above the first. */
.qa-slot :deep(.day:first-child h3) { margin-top: 0.25rem; }

.qa-head  { flex: 1; min-width: 0; display: flex; gap: 0.6rem; align-items: flex-start;
            text-align: left; }
.qa-text  { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 0.15rem; }
.qa-title { font-family: var(--bsc-heading-font, inherit); font-weight: 600; font-size: 0.98rem;
            line-height: 1.35; }
.qa-sum   { font-weight: 400; font-size: 0.9rem; line-height: 1.35;
            color: var(--p-text-muted-color); overflow-wrap: anywhere; }
.qa-badge { flex: none; font-size: 0.72rem; font-weight: 600; letter-spacing: 0.04em;
            text-transform: uppercase; padding: 0.1rem 0.45rem; border-radius: 99px;
            border: 1px solid currentColor; margin-top: 0.15rem; }
.qa-badge.req  { color: #a4580b; }
.qa-badge.opt  { color: var(--p-text-muted-color); border-color: var(--p-content-border-color); }
.qa-badge.done { color: #2e7d4f; }

.qa-body    { display: flex; flex-direction: column; gap: 0.8rem; }
.qa-help    { margin: 0; color: var(--p-text-color); line-height: 1.5; white-space: pre-line; }
.qa-select  { max-width: 12rem; }
.qa-actions { display: flex; justify-content: flex-end; }
.check      { display: flex; gap: 0.5rem; align-items: flex-start; }
.check label { line-height: 1.4; }
.choices    { display: flex; flex-direction: column; gap: 0.5rem; }
.detail     { margin: 0.4rem 0 0 1.75rem; max-width: 20rem; }
.problem    { color: var(--p-red-600); }
</style>
