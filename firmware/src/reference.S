.section .rodata.reference,"a"
.balign 4
.global _binary_reference_pcm_start
.global _binary_reference_pcm_end
_binary_reference_pcm_start:
.incbin "assets/reference.pcm"
_binary_reference_pcm_end:
