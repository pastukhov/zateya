"""Bounded read-only Markdown retrieval, deliberately separate from writer pages.

No symlinks are followed: fwalk supplies directory descriptors and leaf opens use
O_NOFOLLOW. Retrieval is lexical evidence selection, never an intent classifier.
"""
from __future__ import annotations

import hashlib
from difflib import get_close_matches
from itertools import islice
import os
import re
import stat
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote

import yaml

STOP = set('а и но или в во на о об обо с со к ко у из за по для до от не что как какой какая какие который которых них его ее их это там мы я ты вы он она они же ли бы где когда чем почему сколько лучше известно знаем выбрали решили'.split())
SUFFIXES = sorted(('иями','ями','ами','ого','его','ому','ему','ыми','ими','иях','ах','ях','ов','ев','ий','ый','ой','ая','яя','ое','ее','ые','ие','ую','юю','ом','ем','ам','ям','ией','ия','ию','ии','ью','ь','ы','и','а','я','у','ю','е','о','ский','ская','ские','ского','ской','скими','ская','ться','лись','ли'),key=len,reverse=True)
EXCLUDED = {'attachments','attachment','assets','вложения'}


def evidence_years(text):
    visible = re.sub(r'(?i)\]\([^\n)]*\)|https?://[^\s<>]+', ' ', text)
    return set(re.findall(r'(?<!%)\b(?:19|20)\d{2}\b', visible))


def terms(text):
    result=[]
    for word in re.findall(r'[^\W_]+',unicodedata.normalize('NFC',text).casefold().replace('ё','е')):
        if word in STOP or len(word)<2:
            continue
        if re.search('[а-я]',word):
            for suffix in SUFFIXES:
                if word.endswith(suffix) and len(word)-len(suffix)>=3:
                    word=word[:-len(suffix)];break
        result.append(word)
    return result


def canonical_link(vault, path):
    return 'obsidian://open?vault='+quote(Path(vault).name,safe='')+'&file='+quote(path.removesuffix('.md'),safe='')


class VaultRetrieval:
    def __init__(self,vault,*,max_files=3000,max_file_bytes=524288,max_total_bytes=8_000_000,
                 max_results=8,max_context_chars=16000,max_scan_seconds=2.0,respect_ai_review=False,
                 prioritize_zateya=False):
        self.vault=Path(vault).resolve()
        self.respect_ai_review = respect_ai_review
        self.prioritize_zateya = prioritize_zateya
        self.max_files,self.max_file_bytes,self.max_total_bytes=max_files,max_file_bytes,max_total_bytes
        self.max_results,self.max_context_chars=max_results,max_context_chars
        self.max_scan_seconds=max_scan_seconds

    def _walk(self, strict=False):
        def on_error(error):
            if strict:
                raise error

        if self.prioritize_zateya:
            # fwalk itself checks the top directory and refuses symlink roots
            # with follow_symlinks=False, so this does not bypass the safe scan.
            try:
                yield from os.fwalk(self.vault / "Затея", follow_symlinks=False, onerror=on_error)
            except FileNotFoundError:
                if strict and (self.vault / "Затея").exists():
                    raise
            except OSError:
                if strict:
                    raise
        for folder, dirs, files, descriptor in os.fwalk(self.vault, follow_symlinks=False, onerror=on_error):
            if self.prioritize_zateya and Path(folder) == self.vault:
                dirs[:] = [name for name in dirs if name != "Затея"]
            yield folder, dirs, files, descriptor

    def scan(self, *, require_complete=False):
        return self._scan(time.monotonic(), set(), require_complete)[0]

    def _scan(self, start, prior_paths, require_complete=False):
        statuses = {}
        by_name = {}
        scanned=0;total=0;entries=0;truncated=False;skipped=0;documents={};headlines={};bodies={};categories={}
        for folder,dirs,files,descriptor in self._walk(require_complete):
            entries+=len(dirs)
            if entries>20000 or time.monotonic()-start>self.max_scan_seconds:
                if require_complete:
                    raise TimeoutError('incomplete vault scan')
                truncated=True;break
            dirs[:]=sorted(d for d in dirs if not d.startswith('.') and d.casefold() not in EXCLUDED)
            relative_folder = (Path(folder).relative_to(self.vault)).as_posix()
            if self.prioritize_zateya:
                # The managed knowledge pages precede raw ideas and recordings.
                priority = {"wiki": 0, "ideas": 1, "builds": 2} if relative_folder == "Затея" else (
                    {"concepts": 0} if relative_folder == "Затея/wiki" else {}
                )
                dirs.sort(key=lambda name: (priority.get(name, 3), name))
            for name in sorted(files, key=lambda name: (
                (Path(relative_folder) / name).as_posix() not in prior_paths, name
            ) if self.prioritize_zateya else name):
                entries+=1
                if scanned>=self.max_files or entries>20000 or total>=self.max_total_bytes or time.monotonic()-start>self.max_scan_seconds:
                    if require_complete:
                        raise TimeoutError('incomplete vault scan')
                    truncated=True;break
                if name.startswith('.') or not name.lower().endswith('.md'):
                    continue
                relative=(Path(folder)/name).relative_to(self.vault).as_posix()
                if len(relative)>512:
                    truncated=True;skipped+=1;continue
                try:
                    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=descriptor)
                    with os.fdopen(fd,'rb') as stream:
                        info=os.fstat(stream.fileno())
                        if not stat.S_ISREG(info.st_mode):continue
                        scanned+=1
                        cap=min(self.max_file_bytes,self.max_total_bytes-total)
                        if require_complete and cap < info.st_size <= self.max_file_bytes:
                            raise TimeoutError('vault scan byte limit')
                        if info.st_size>cap:
                            truncated=True;skipped+=1;continue
                        raw=stream.read(cap+1)
                        total+=len(raw)
                        if require_complete and len(raw) != info.st_size:
                            raise OSError("file changed during vault scan")
                        if len(raw)>cap:truncated=True;continue
                    text=raw.decode('utf-8')
                except OSError:
                    if require_complete and not stat.S_ISLNK(os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode):
                        raise
                    skipped+=1;continue
                except UnicodeDecodeError:
                    skipped+=1;continue
                if self.respect_ai_review:
                    from .eligibility import ai_excluded
                    if ai_excluded(text):
                        skipped += 1
                        continue
                # Keep the actual revision for verification, but never quote a generated preview.
                text = without_previews(text)
                title=Path(name).stem;aliases=[]
                if text.startswith('---\n') and '\n---\n' in text[:8192]:
                    try:
                        frontmatter=text[4:].split('\n---\n',1)[0]
                        frontmatter=frontmatter.replace('<!-- site-private:start -->','').replace('<!-- site-private:end -->','')
                        meta=yaml.safe_load(frontmatter)
                        if isinstance(meta,dict):
                            if isinstance(meta.get('status'), str):
                                statuses[relative] = meta['status'].casefold()
                            category=meta.get('category',[])
                            if isinstance(category,str):category=[category]
                            if isinstance(category,list):categories[relative]=[x for x in category[:20] if isinstance(x,str)]
                            if isinstance(meta.get('title'),str):title=meta['title'][:200]
                            values=meta.get('aliases',[])
                            if isinstance(values,str):values=[values]
                            if isinstance(values,list):aliases=[a[:200] for a in values[:20] if isinstance(a,str)]
                    except yaml.YAMLError:pass
                else:
                    heading=re.search(r'(?m)^# ([^\n]+)',text)
                    if heading:title=heading[1][:200]
                headline=set(terms(title+' '+Path(name).stem+' '+' '.join(aliases)))
                body=set(terms(text))
                record=(0,0,relative,title,text,hashlib.sha256(raw).hexdigest())
                by_name.setdefault(name, []).append(relative)
                documents[relative]=record
                headlines[relative]=headline; bodies[relative]=body
            if not require_complete and truncated and (scanned>=self.max_files or entries>20000 or total>=self.max_total_bytes or time.monotonic()-start>self.max_scan_seconds):break
        return documents, headlines, bodies, statuses, by_name, categories, scanned, skipped, truncated

    def search(self,question,prior=None,*,expanded=False,refine=None,semantic=None):
        start=time.monotonic(); query=set(terms(question)); old=set(terms((prior or {}).get('question','')))
        prior_paths=set((prior or {}).get('paths',[])[:8])
        (documents, headlines, bodies, statuses, by_name, categories,
         scanned, skipped, truncated) = self._scan(start, prior_paths)
        # Resolve references against the safely scanned corpus only.
        def resolve(source,target):
            if target.startswith('[[') and target.endswith(']]'):
                target = target[2:-2]
            target=target.strip().split('|',1)[0].split('#',1)[0]
            if not target or Path(target).is_absolute() or '..' in Path(target).parts:return None
            if not target.endswith('.md'):target+='.md'
            paths=[target,(Path(source).parent/target).as_posix()]
            selected=next((path for path in paths if path in documents),None)
            if selected:return selected
            matches = by_name.get(Path(target).name, [])
            if '/' in target:
                matches = [path for path in matches if path.endswith('/' + target)]
            return matches[0] if len(matches)==1 else None
        if refine is not None:
            # The caller can refine an ASR query using only current, permitted
            # prior notes already read by this scan. Never reopen paths from history.
            prior_pages = [dict(path=path, title=documents[path][3], content=documents[path][4])
                           for path in sorted(prior_paths & documents.keys())]
            for page in prior_pages:
                page["targets"] = {resolve(page["path"], name) for name in
                                   re.findall(r"\[\[([^\]\n]+)\]\]", page["content"][:4000])}
            question, prior = refine(question, prior_pages)
            query = set(terms(question))
            old = set(terms((prior or {}).get('question', '')))
            prior_paths = set((prior or {}).get('paths', [])[:8])
            from .current_evidence import BOOKING, period_filter, prioritize

        # Only voice search uses a semantic ranker. It can see neither
        # rejected documents nor descriptors from outside the current scan.
        similarities = {}
        lexical = {}
        if semantic and self.respect_ai_review and getattr(semantic, 'indexed', False) is True:
            similarities, lexical = semantic.rank(question, documents)
        elif semantic and self.respect_ai_review:
            samples = {}
            for path, (_, _, _, title, body, _) in documents.items():
                start = 0
                if body.startswith("---\n") and "\n---\n" in body[:8192]:
                    start = body.index("\n---\n", 4) + 5
                span = max(0, len(body) - start - 650)
                positions = sorted({start + span*i//3 for i in range(4)}) if span > 300 else [start]
                samples[path] = [(pos, title[:100] + "\n" + body[pos:pos+650]) for pos in positions]
            similarities = semantic(question, samples)
        filler = set(terms("про нас работает работают меня мой моя наши наш нашем нашей моего мне устроен устроена расскажи пожалуйста подробнее какие покажи напомни"))
        required = min(2, max(1, len(query - filler)))
        if refine is not None and BOOKING.search(question):
            query.update(terms('бронирования бронь'))
        focus = query - filler
        spoken = set(terms(question.split(". ", 1)[0])) - filler
        relevant = set()
        # Correct only unrecognized words to unambiguous nearby indexed terms.
        vocabulary=set().union(*headlines.values()) if headlines else set()
        for word in sorted(query-vocabulary)[:24]:
            if time.monotonic()-start>self.max_scan_seconds:break
            if not 5<=len(word)<=40:continue
            matches=get_close_matches(word, sorted(v for v in vocabulary if abs(len(v)-len(word))<=2 and v[0]==word[0])[:5000], n=2, cutoff=.77 if expanded else .82)
            if len(matches)==1:
                query.add(matches[0])
        decision_question=bool(re.search(r'заплан|решил|выбр|последовательност|порядок|порядке|принят|решени|окончательн|основн',question.casefold()))
        # Match the requested boundary in a primary ordered list, regardless
        # of subject. Ordinary descriptions keep the usual title ranking.
        boundary = re.search(r'(?i)\b(?:до|после|перед)\s+([^,.!?;:]+)', question)
        boundary_terms = set(terms(boundary[1])) if boundary else set()

        def primary_sequence(text):
            if not boundary_terms:
                return False
            main = False
            for line in text.splitlines():
                if line.startswith('#'):
                    main = bool(re.match(r'(?i)^#{1,6} (основн|принят|утвержд|окончательн|согласован|итог)', line))
                elif main and ('→' in line or '->' in line or '⟶' in line) and boundary_terms & set(terms(line)):
                    return True
            return False

        # Explicit follow-up about a decision borrows the previous search terms.
        contextual=bool(old and (re.search(r'\b(них|там|этот|этой|него|последовательности|порядке)\b',question.casefold())))
        wanted=query | (old if contextual else set())
        candidates=[]
        for path,record in documents.items():
            direct=12*len(query & headlines[path])+2*len(query & bodies[path])
            score=direct+lexical.get(path, 0)+(.35 if not contextual else 3)*len(old & bodies[path])
            if path in prior_paths:score+=2
            similarity, _ = similarities.get(path, (0, 0))
            if refine is not None:
                exact = focus & bodies[path]
                top = focus & headlines[path]
                # Expanded terms improve ranking but cannot on their own turn
                # unrelated body matches into evidence for a specific subject.
                anchors = spoken if len(spoken) >= 2 else focus
                semantic_floor = .60 if required > 1 and not top else (.46 if exact else .50)
                confident = (path in prior_paths or bool(top)
                             or len(anchors & bodies[path]) >= required
                             or bool(boundary_terms and primary_sequence(record[4]))
                             or similarity >= semantic_floor)
                if not confident:
                    continue
                relevant.add(path)
                if similarity >= .35:
                    score += 40 * similarity
            if not score:
                continue
            status = statuses.get(path)
            if direct and primary_sequence(record[4]) and status not in ('draft', 'superseded', 'archived'):
                score += 40
            if decision_question and direct:
                if status in ('approved', 'confirmed', 'accepted', 'final'):
                    score += 8
                elif status in ('draft', 'superseded', 'archived'):
                    score *= .75
                elif re.search(r'(?im)^#{1,6} (?:принятое решение|окончательн|утвержд)', record[4]):
                    score += 4
            candidates.append((score,direct,*record[2:]))
        related={};neighbors=0
        votes = {}
        for score,direct,path,title,content,sha in sorted(candidates,key=lambda p:(-p[0],p[2]))[:(24 if expanded else 8)]:
            if not direct and not contextual:continue
            targets = {resolve(path, name) for name in categories.get(path, [])}
            for target in targets:
                if target and target!=path:
                    votes[target] = votes.get(target, 0) + 1
                    boost=score+4 if decision_question else score*.7
                    related[target]=max(related.get(target,0),boost)
            for match in islice(re.finditer(r"\[\[([^]\n]+)\]\]",content),20):
                target=resolve(path,match[1])
                if target and target!=path and target not in related and neighbors<4:
                    related[target]=.5;neighbors+=1
        by_path={item[2]:item for item in candidates}
        for path,score in related.items():
            if refine is not None and path not in relevant and not (decision_question and votes.get(path)):
                continue
            record=by_path.get(path,documents[path])
            # Multiple independent drafts pointing to the same decision page
            # outweigh incidental title matches in unrelated notes.
            if decision_question and votes.get(path, 0) >= 2 and re.search(
                r'(?im)^#{1,6} (?:основн|окончательн|принят|утвержд)', record[4]
            ):
                score += min(votes[path], 4) * 3
            by_path[path]=(max(record[0],score),*record[1:])
        from .quality import expansion
        extra, pattern = expansion(question) if refine else ('', '')
        labels, passages = {}, {}
        if refine:
            matches_period = period_filter(question)
            by_path = {p: row for p, row in by_path.items() if matches_period(row)}
            labels, passages = prioritize(question, by_path, documents, statuses, resolve, prior_paths, matches_period)
        # Retry weak factual matches on the same permitted snapshot. Expanded
        # words never qualify a new document without the original anchors.
        if pattern:
            intent = re.compile(pattern)
            extra_terms = set(terms(extra))
            leader = max(by_path, key=lambda p: by_path[p][0], default=None)
            retry = (not leader or not intent.search(by_path[leader][4])
                     or not extra_terms.intersection(headlines[leader]))
            if retry:
                wanted.update(extra_terms)
            subjects = set()
            if 'перелеты' in extra:
                subjects = set(terms(question)) - set(terms(
                    'когда обратный вылет прилёт перелёт вылетаем прилетаем обратно время дата рейс во сколько'))
                subjects = {t for t in subjects if any(t in headlines[p] or t in bodies[p] for p in by_path)}
            for path, row in list(by_path.items()):
                if subjects and not subjects.intersection(headlines[path] | bodies[path]):
                    continue
                if intent.search(row[4]):
                    boost = 20 + 16 * len(extra_terms & headlines[path])
                    if 'перелеты' in extra and re.search(r'(?i)перел[её]т|рейс|авиабилет', row[3]):
                        boost += 40
                    if statuses.get(path) == 'active':
                        boost += 15
                    by_path[path] = (row[0]+boost, *row[1:])
        candidates=list(by_path.values())
        pages=[];budget=self.max_context_chars;quote_budget=6000
        ranked_pages=sorted(candidates,key=lambda p:(-p[0],p[2]))
        if expanded and len(ranked_pages)>self.max_results:
            leaders=min(3,self.max_results)
            ranked_pages=ranked_pages[:leaders]+ranked_pages[self.max_results:]+ranked_pages[leaders:self.max_results]
        for score,direct,path,title,text,sha in ranked_pages:
            if len(pages)>=self.max_results or budget<=0:
                truncated=True;break
            def relevance(passage):
                score=len(wanted & set(terms(passage)))
                if pattern:
                    score += 12 * min(3, len(intent.findall(passage)))
                    if 'перелеты' in extra and '|' in passage and intent.search(passage):
                        score += 15
                if boundary_terms and primary_sequence(passage):score+=45
                if decision_question and re.search(r'(?im)^#{1,6} (?:основн|окончательн|принят|подтвержд|итог)',passage):
                    score+=45
                if decision_question and '→' in passage:score+=5
                if decision_question and re.search(r'(?m)^\*\*[^\n]*→[^\n]*\*\*$',passage):score+=60
                return score
            windows=[(relevance(text[i:i+1600]),i,text[i:i+1600]) for i in range(0,len(text),1360)]
            windows.extend((relevance(match[0][:1600]),match.start(),match[0][:1600]) for match in re.finditer(r'(?ms)^#{1,6} [^\n]+\n.*?(?=^#{1,6} |\Z)',text))
            sim, offset = similarities.get(path, (0, 0))
            if sim >= .42:
                excerpt = text[offset:offset+1600]
                vector_score = relevance(excerpt)+4
                # A vector match can point at a caption. Keep the strongest
                # lexical passage eligible alongside it within the same budget.
                if refine:
                    lexical_best = max(windows, key=lambda w: w[0], default=None)
                    if lexical_best and 3 <= lexical_best[0] < vector_score:
                        windows.append((vector_score, *lexical_best[1:]))
                windows.append((vector_score, offset, excerpt))
            if path in passages:
                priority = max(w[0] for w in windows)+1
                windows.extend((priority, text.index(part), part) for part in passages[path])
            ranked=sorted(windows,key=lambda item:(-item[0],item[1]))
            best=ranked[0][0]
            chosen=[]
            for item in ranked:
                if not expanded and item[0]!=best:break
                if any(item[1]<other[1]+len(other[2]) and other[1]<item[1]+len(item[2]) for other in chosen):continue
                chosen.append(item)
                if len(chosen)>=(2 if best else 1):break
            chosen.sort(key=lambda item:item[1])
            content='\n…\n'.join(w[2] for w in chosen)[:min(budget,3400)]
            if len(content)<len(text):truncated=True
            snippets=[]
            for section in content.split('\n…\n'):
                if pattern:
                    for line in section.splitlines():
                        hit = intent.search(line)
                        if hit:
                            pos = max(0, hit.start()-180)
                            snippets.append((100+relevance(line), line[pos:pos+500]))
                for match in re.finditer(r'[^.!?\n]+(?:[.!?]|(?=\n)|$)',section):
                    sentence=match[0].strip()
                    for offset in range(0,len(sentence),500):
                        snippet=sentence[offset:offset+500]
                        if snippet:
                            preceding=section[:match.start()]
                            headings=re.findall(r'(?m)^#{1,6} ([^\n]+)',preceding)
                            authoritative=bool(headings and re.match(r'(?i)основн|окончательн|принят|подтвержд|итог',headings[-1]))
                            weight = relevance(snippet) + (20 if decision_question and authoritative else 0)
                            if refine and re.search(r'(?i)гипотез|предположен|пока не подтвержд', snippet):
                                weight += 3
                            if refine and ('[[' in snippet or snippet.startswith('#')):
                                weight -= 2
                            snippets.append((weight, snippet))
            candidates_quotes=[]
            for _,snippet in sorted(snippets,key=lambda item:-item[0]):
                if len(candidates_quotes)>=4 or quote_budget<len(snippet):break
                if any(item['quote']==snippet for item in candidates_quotes):continue
                ref='q-'+hashlib.sha256((path+'\0'+sha+'\0'+snippet).encode()).hexdigest()[:16]
                candidates_quotes.append(dict(id=ref,quote=snippet));quote_budget-=len(snippet)
            pages.append(dict(path=path,title=title,content=content,sha256=sha,quotes=candidates_quotes,
                              link=canonical_link(self.vault,path),content_truncated=len(content)<len(text)))
            if path in labels:
                pages[-1]["evidence_status"] = labels[path]
            budget-=len(content)
        return {'retrieved_pages':pages,'search':dict(coverage='bounded_local_scan',scanned_files=scanned,
                skipped_files=skipped,truncated=truncated,matched_files=len(candidates),max_files=self.max_files,
                max_file_bytes=self.max_file_bytes,max_total_bytes=self.max_total_bytes,
                max_results=self.max_results,max_context_chars=self.max_context_chars)}


def without_previews(text):
    if '<!-- zateya:' in text:
        text = re.sub(r'\n\n(?:<!-- site-private:start -->\n<!-- zateya:topic:start -->'
                      r'.*?<!-- zateya:topic:end -->\n<!-- site-private:end -->|'
                      r'<!-- zateya:night:start -->.*?<!-- zateya:night:end -->)\n?',
                      lambda m: '\n\n' if m.end() < len(text) else '', text, flags=re.S)
    return text
