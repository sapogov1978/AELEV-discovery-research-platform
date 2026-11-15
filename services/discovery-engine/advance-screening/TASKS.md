# Незавершённые работы Advance Screening

Текущий core переведён на opaque provider contract по ADR-0012; provider release ещё не допущен.

- [ ] получить независимый immutable provider image и проверить подпись/digest;
- [ ] выдать отдельные mTLS identities core и provider;
- [ ] провести ограниченный live-test `SITE_RELEVANCE` на репрезентативном публичном материале;
- [ ] закрепить admission scopes и quality report без копирования provider implementation в DRP;
- [ ] подтвердить crash/replay, backup/restore и длительное ресурсное испытание;
- [ ] завершить production OIDC/PKCE и авторизацию операторских команд.
