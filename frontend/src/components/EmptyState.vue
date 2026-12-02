<script setup lang="ts">
import { FileQuestion } from 'lucide-vue-next'

defineProps<{ title: string; detail?: string }>()
</script>

<template>
  <div class="empty-state">
    <FileQuestion :size="28" />
    <h2>{{ title }}</h2>
    <p v-if="detail">{{ detail }}</p>
    <slot />
  </div>
</template>
