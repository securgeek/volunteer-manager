<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import Button from 'primevue/button'
import Message from 'primevue/message'
import Tag from 'primevue/tag'
import { portal_get } from '../../composables/usePortal.js'

const router = useRouter()
// open | closed | full — the card says so up front rather than after a click. "full" is the
// portal's own rule (signup_state): no two open shifts that can be picked together, so the
// form couldn't be finished. The server refuses on the same rule, so the two can't disagree.
const signup = ref('open')
const slots  = ref([])
onMounted(async () => {
  const [s, t] = await Promise.all([portal_get('signup/status'), portal_get('timeslots')])
  if (s.ok) signup.value = s.body.state
  if (t.ok) slots.value = t.body.timeslots
})

// Grouped by day, in the portal's order. No counts: `remaining` includes the overbooking
// margin, so a number would overstate the real openings.
const days = computed(() => {
  const out = []
  for (const t of slots.value) {
    let day = out.find(d => d.day_key === t.day_key)
    if (!day) out.push(day = { day_key: t.day_key, day_str: t.day_str, slots: [] })
    day.slots.push(t)
  }
  return out
})
// Closed may mean the schedule isn't pushed yet, and "Open" tags there would mislead.
const show_slots = computed(() => signup.value !== 'closed' && slots.value.length > 0)
</script>

<template>
  <!-- vol_signup.md §5: two equal-weight cards, no form fields on the page itself. -->
  <div class="home">
    <div class="cards">
      <div class="apply-card">
        <h2>New Volunteer</h2>
        <p v-if="signup === 'closed'">Signups open soon. Check back here to sign up and pick
           your shifts.</p>
        <p v-else-if="signup === 'full'">Every volunteer shift has been taken. Thank you for
           your interest!</p>
        <p v-else>Sign up to volunteer and pick the shifts that work for you.</p>
        <Message v-if="signup === 'full'" severity="warn" :closable="false" class="full-notice">
          All Volunteer Slots are Full
        </Message>
        <Button v-else label="Get started" :disabled="signup !== 'open'"
                @click="router.push('/apply/signup')" />
      </div>
      <div class="apply-card">
        <h2>Existing Volunteer</h2>
        <p>Sign in to see the shifts you've been given.</p>
        <Button label="Sign in" severity="secondary" @click="router.push('/apply/login')" />
      </div>
    </div>
    <div v-if="show_slots" class="apply-card shifts">
      <h2>Volunteer Shifts</h2>
      <div v-for="d in days" :key="d.day_key" class="day">
        <h3>{{ d.day_str }}</h3>
        <div v-for="t in d.slots" :key="t.key" class="slot" :class="{ off: t.full }">
          <span class="slot-label">{{ t.time_str }}</span>
          <Tag v-if="t.full" severity="secondary" value="Full" />
          <Tag v-else severity="success" value="Open" />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.home  { display: flex; flex-direction: column; gap: 1rem; width: 100%; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr));
         gap: 1rem; width: 100%; }
.cards .apply-card { max-width: none; display: flex; flex-direction: column; }
.cards .apply-card p { flex: 1; }
.home .shifts { max-width: none; }
.full-notice { text-align: center; font-weight: 600; }
.day h3    { font-size: 0.95rem; margin: 1rem 0 0.5rem; }
.slot      { display: flex; align-items: center; gap: 0.6rem; padding: 0.45rem 0.6rem;
             border: 1px solid var(--p-content-border-color); border-radius: 6px;
             margin-bottom: 0.4rem; }
.slot.off  { opacity: 0.55; }
.slot-label { flex: 1; }
</style>
