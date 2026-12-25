"""Inspect the reserve squad and verify skill counts in the codex."""

from src.data.page import page_commission, page_main, page_menu
from src.image import kibo_survey as kb


class Survey:
    def __init__(self, task):
        self.task = task
        self.words = task.lang.kibo_survey
        self.names_before = None

    def region(self, left, top, right, bottom):
        return self.task.box_of_screen(left / 1920, top / 1080, right / 1920, bottom / 1080)

    def text(self, f, left, top, right, bottom, *, threshold=0.76):
        boxes = self.task.ocr(box=self.region(left, top, right, bottom), frame=f, threshold=threshold)
        return "".join(kb.normalize(b.name) for b in boxes)

    def lines(self, f, bounds):
        boxes = self.task.ocr_batch([self.region(*b) for b in bounds], frame=f, threshold=0.65)
        return [kb.normalize(b.name) if b else "" for b in boxes]

    def cards(self, f, w=42, h=10):
        return self.lines(f, [(x - w, y - h, x + w, y + h) for x, y in map(kb.slot_center, range(30))])

    def tap(self, x, y, delay=0.62):
        self.task.click(x / 1920, y / 1080, down_time=0.075)
        self.task.sleep(delay)

    def key(self, name, delay=0.68):
        self.task.send_key(name, down_time=0.1)
        self.task.sleep(delay)

    def frames(self, seconds, label):
        for f in self.task.loop(seconds, raise_if_time_out=False):
            if f is not None and f.shape[0] >= 720 and abs(f.shape[1] / f.shape[0] - 16 / 9) < 0.012:
                yield f
            self.task.sleep(0.1)
        raise TimeoutError("Kibo survey: " + label)

    def edit(self, f):
        return self.words.quick in self.text(f, 15, 9, 267, 88)

    def house(self, f):
        m = self.words.house.search(self.text(f, 820, 370, 1100, 450))
        return int(m[1]) if m and self.edit(f) else None

    def dismiss_card(self, f):
        # A pet tooltip can cover the last digit of the house number or
        # obscure the grid. Verify its title and skill row before dismissing.
        if self.words.save not in self.text(f, 1440, 940, 1880, 1030):
            return False
        titles = self.task.ocr(box=self.region(320, 204, 1700, 417), frame=f, threshold=0.70)
        for title in titles:
            if not kb.species(title.name):
                continue
            # Full-width OCR shrinks the small level labels. Anchor the crop to
            # the card title so labels outside this card cannot count either.
            left = max(0, round(title.x * 1920 / f.shape[1]) - 20)
            levels = self.text(f, left, 700, min(left + 404, 1920), 907)
            if levels.upper().count("LV.") >= 2:
                self.tap(309, 265, 0.68)
                return True
        return False

    def show_house(self, slot, house=None):
        # The initial squad check never needs to page through the collection.
        for f in self.frames(12 if house is None else 42, "kibo list"):
            if self.task.is_loading_screen(f) or not self.edit(f):
                continue
            current = self.house(f)
            selected = kb.selected_slot(f)
            if selected is not None and self.dismiss_card(f):
                continue
            if not current and self.words.choose not in self.text(f, 840, 369, 1080, 465):
                continue
            if selected != slot or not current:
                self.tap(*kb.PET_CENTERS[slot], 0.85)
            elif not kb.names_on(f):
                self.tap(543, 1013)
            elif house is not None and current != house:
                self.tap(125 if current > house else 1782, 670, 0.58)
            else:
                return current, f

    def assign(self, slot, name, spot):
        page, index = spot
        x, y = kb.slot_center(index)
        sent = False
        for f in self.frames(18, "assign " + name):
            if not self.edit(f):
                continue
            if not sent:
                _, f = self.show_house(slot, page)
            if sent and self.dismiss_card(f):
                continue
            if self.house(f) != page or kb.selected_slot(f) != slot:
                continue
            if kb.species(self.cards(f)[index]) != name:
                raise ValueError("Kibo moved: " + name)
            if kb.selected_pet(f, index):
                if sent and kb.texture(f, kb.PET_CENTERS[slot]) > 10:
                    return
                raise ValueError("Already assigned to a different member")
            sent = True
            self.tap(x, y - 32, 0.99)

    def at(self, page, frame):
        return self.task._ui_page_appear_in_frame(page, frame)

    def codex_grid(self, f):
        rows = self.task.ocr(box=self.region(105, 115, 1780, 191), frame=f, threshold=0.68)
        cells = [""] * 7
        for item in rows:
            x = item.center()[0] * 1920 / f.shape[1]
            col = round((x - 184) / 241)
            if 0 <= col < 7 and abs(x - 184 - col * 241) < 63:
                cells[col] = item.name
        return kb.page_index(cells)

    def codex(self, name=None):
        index = kb.INDEX[name] if name else 0
        target, position = divmod(index, 21)

        for f in self.frames(36, "codex " + (name or "")):
            if self.task.is_loading_screen(f):
                continue
            if self.at(page_main, f):
                self.key("esc", 0.88)
            elif self.at(page_menu, f) and self.words.codex in self.text(f, 1210, 867, 1470, 1038):
                self.tap(1342, 973, 1)
            elif self.words.codex in self.text(f, 11, 6, 302, 92):
                page = self.codex_grid(f)
                if page is None:
                    if self.words.ecology not in self.text(f, 1240, 358, 1624, 439):
                        continue
                    if name and name in self.text(f, 21, 163, 765, 310):
                        return f
                    self.key("esc", 1)
                elif name is None:
                    return f
                elif page != target:
                    self.tap(1855 if page < target else 61, 535, 0.82)
                else:
                    row, col = divmod(position, 7)
                    self.tap(223 + 241 * col, 246 + 284 * row, 1.45)
            elif self.at(page_commission, f):
                self.key("esc", 0.95)

    def detail(self, f, name):
        words = self.task.ocr(box=self.region(1263, 217, 1818, 525), frame=f, threshold=0.67)
        texts = [kb.normalize(box.name) for box in words]
        line = "".join(texts)
        if name not in line or self.words.skill not in line or self.words.ecology not in line:
            return
        exp = self.words.level_exp.search(line)
        band = int(exp[2]) if exp else None
        title_parts = []
        for box, text in zip(words, texts, strict=True):
            x, y = box.center()
            y = y * 1080 / f.shape[0]
            if y > 471 and (value := kb.counter(text)):
                return (*value, band)
            if 435 <= y <= 505 and x * 1920 / f.shape[1] > 1420:
                title_parts.append((y, x, text))
        # At the final tier the counter disappears. The target text also appears
        # on unfinished rows, so only a checked skill for this species counts.
        # The OCR backend sometimes orders a wrapped "50" before the first line.
        title = "".join(text for _, _, text in sorted(title_parts))
        last = kb.TIERS[-1]
        if title == f"累计释放{name}{self.words.skill}{last}次" and kb.skill_checked(f):
            return last, last, band

    def read(self, names):
        result = {}
        for name in names:
            f = self.codex(name)
            if f is None:
                continue
            data = self.detail(f, name)
            for _ in range(2):
                self.task.sleep(0.25)
                fresh = self.task.next_frame()
                if fresh is None:
                    continue
                later = self.detail(fresh, name)
                if later and data == later:
                    result[name] = later
                    self.task.logger.info(f"Survey | {name} {later[0]}/{later[1]}")
                    break
                data = later
        self.codex()
        return result

    def team(self, f):
        if self.text(f, 15, 6, 220, 85) != self.words.party:
            return
        preset = kb.squad_name(self.text(f, 1510, 0, 1810, 98))
        if not preset:
            return
        action = self.text(f, 1588, 944, 1870, 1040)
        if action == self.words.activate and self.words.edit in self.text(f, 1284, 943, 1572, 1040):
            return preset, False
        if action == self.words.edit:
            return preset, True

    def leave_panel(self, f):
        message = self.text(f, 639, 463, 1300, 594)
        if (
            self.words.inactive in message
            and self.words.leave in message
            and self.text(f, 1100, 620, 1380, 709) == self.words.confirm
        ):
            self.tap(1248, 661, 1)
        elif self.edit(f) or self.at(page_menu, f) or self.team(f) or self.words.codex in self.text(f, 11, 6, 302, 92):
            self.key("esc", 1.04)
        elif self.at(page_commission, f):
            self.key("esc", 1.1)
        elif self.at(page_main, f):
            return True
        return False

    def field(self):
        for f in self.frames(46, "field"):
            if not self.task.is_loading_screen(f) and self.leave_panel(f):
                return

    def squad(self, target=None):
        chosen = False
        for f in self.frames(54, "squad"):
            if self.task.is_loading_screen(f):
                continue
            if state := self.team(f):
                n, active = state
                if target is None:
                    if active:
                        return n
                    continue
                if n != target:
                    self.tap(1797 if (target - n) % 10 <= 5 else 120, 540, 0.98)
                elif active:
                    raise ValueError("Active team cannot be edited")
                else:
                    self.tap(1454, 1001, 1.35)
                    chosen = True
            elif self.edit(f) and chosen:
                if self.words.choose in self.text(f, 840, 369, 1080, 465):
                    return f
            elif self.at(page_menu, f) and self.words.party in self.text(f, 1315, 57, 1385, 98):
                self.tap(1346, 54, 1.52)
            elif self.at(page_main, f):
                self.key("esc", 0.94)
            else:
                self.leave_panel(f)

    def check_editor(self, preset, team, *, allow_empty=False):
        frame = self.squad(preset)
        if self.names_before is None:
            self.names_before = kb.names_on(frame)
        if allow_empty and kb.new_party(frame, 0):
            for fresh in self.frames(4, "empty reserve"):
                if self.edit(fresh) and self.words.choose in self.text(fresh, 840, 369, 1080, 465):
                    if kb.new_party(fresh, 0):
                        return False
                    break
        if not team.get("signature"):
            raise ValueError("The chosen squad already has members")
        try:
            self.show_house(0)
        except TimeoutError:
            # Nothing was written. Only back out of the verified editor,
            # then re-enter the same inactive preset and check all six slots.
            fresh = self.task.next_frame()
            if (
                fresh is None
                or self.task.is_loading_screen(fresh)
                or not self.edit(fresh)
                or self.words.save not in self.text(fresh, 1440, 940, 1880, 1030)
            ):
                raise
            self.task.logger.warning("Survey | reopening reserve editor after list timeout")
            self.key("esc", 1.05)
            self.squad(preset)
            self.show_house(0)
        for f in self.frames(5, "unexpected squad members"):
            if self.house(f) and kb.selected_slot(f) == 0 and kb.matches(kb.lineup(f), team["signature"]):
                return True

    def save_team(self, preset, team, members):
        _, f = self.show_house(0)
        signature = kb.lineup(f)
        for f in self.frames(22, "confirm team"):
            if state := self.team(f):
                if state[0] != preset:
                    raise ValueError("Unexpected squad")
                team.update(signature=signature, members=members)
                return
            if (
                self.house(f)
                and kb.selected_slot(f) == 0
                and kb.matches(kb.lineup(f), signature)
                and self.words.save in self.text(f, 1440, 940, 1880, 1030)
            ):
                self.tap(1708, 997, 1.52)

    def initialize(self, preset, record):
        if self.check_editor(preset, record.team, allow_empty=True):
            return
        for slot in range(3):
            for f in self.frames(10, "fill empty role"):
                if not self.edit(f) or self.words.choose not in self.text(f, 840, 369, 1080, 465):
                    continue
                if kb.new_party(f, slot + 1):
                    break
                if kb.new_party(f, slot):
                    self.tap(295 + 147 * slot, 530, 1.03)
        self.save_team(preset, record.team, [])
        record.save()
        self.check_editor(preset, record.team)

    def claim(self):
        self.codex()
        pending = False
        retry_at = 0
        seen = False
        idle = 0
        for f in self.frames(48, "survey reward"):
            if self.words.codex in self.text(f, 11, 6, 302, 92) and self.codex_grid(f) is not None:
                if self.words.reward in self.text(f, 1700, 925, 1920, 1077):
                    idle = 0
                    if not seen and self.task.active_time() >= retry_at:
                        pending = True
                        retry_at = self.task.active_time() + 3
                        self.tap(1836, 975, 1.32)
                elif not pending or seen:
                    idle += 1
                    if idle >= 2:
                        return seen
            elif (
                pending
                and self.words.level in self.text(f, 790, 277, 1326, 408)
                and self.words.proceed in self.text(f, 795, 925, 1165, 1045)
            ):
                if not seen:
                    items = self.task.ocr(box=self.region(610, 546, 1310, 638), frame=f, threshold=0.76)
                    self.task.logger.info(f"Survey | reward quantities {[b.name for b in items]}")
                    seen = True
                self.tap(960, 985, 1.1)

    def restore_labels(self):
        if self.names_before is not False:
            return
        for f in self.frames(6, "restore display names"):
            if not self.house(f):
                continue
            if not kb.names_on(f):
                return
            self.tap(543, 1013)
