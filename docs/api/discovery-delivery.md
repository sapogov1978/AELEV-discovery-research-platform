# Discovery Delivery

Каждый владелец сохраняет exact payload, digest, sender, recipient, generation, attempt and acknowledgement state before publication. Повтор тех же байтов идемпотентен; другой payload под тем же identity отклоняется.

Delivery history является owner-local каноническим техническим состоянием и входит в backup/restore. Повторная публикация декларации не восстанавливает receiver history, tombstones или sequence boundaries.
