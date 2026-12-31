"""可编辑示例图源。使用 Python 3 和 Pillow 运行本文件，重新生成同目录的三张 PNG。"""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ASSETS = Path(__file__).resolve().parent
WIDTH = 1320
NAVY, INK, MUTED = "#102F46", "#15354B", "#425F72"
BG, LINE, WIRE = "#F3F7FA", "#D4E0E8", "#507083"
BLUE, TEAL, GOLD = "#1A588F", "#09695E", "#A84F11"
PALE = {BLUE: "#EAF3FC", TEAL: "#E3F7F1", GOLD: "#FFF2DE", NAVY: "#ECF2F6"}
FONTS = Path("/System/Library/Fonts")


@lru_cache(None)
def font(size, face):
    if (FONTS / "Hiragino Sans GB.ttc").exists():
        path = FONTS / ("Menlo.ttc" if face == "mono" else "Hiragino Sans GB.ttc")
        return ImageFont.truetype(str(path), size, index=2 if face == "bold" else 0)
    names = {"regular": "NotoSansCJK-Regular.ttc", "bold": "NotoSansCJK-Bold.ttc",
             "mono": "DejaVuSansMono.ttf"}
    return ImageFont.truetype(names[face], size)


class Diagram:
    def __init__(self, number, title, subtitle, height):
        self.canvas = Image.new("RGB", (WIDTH, height), BG)
        self.d = ImageDraw.Draw(self.canvas)
        self.d.rectangle((0, 0, WIDTH, 140), fill=NAVY)
        self.box(36, 29, 7, 81, "#55D2B6", radius=3)
        self.text(64, 48, title, 39, "white", "bold")
        self.text(64, 101, subtitle, 22, "#D1E3EF")
        self.text(1276, 48, f"通用示例   /   {number:02}", 24, "white", "bold", "r")
        self.text(1276, 101, "设备借用   ·   V1.0", 21, "#9DC7D5", align="r")

    def text(self, x, y, label, size=22, color=INK, face="regular", align="l", limit=None):
        f = font(size, face)
        left, top, right, bottom = f.getbbox(label)
        width = right - left
        x -= {"l": 0, "c": width // 2, "r": width}[align]
        if (limit and width > limit) or x < 0 or x + width > WIDTH:
            raise ValueError(f"文字超宽：{label} ({width})")
        self.d.text((x - left, y - (top + bottom) // 2), label, color, font=f)

    def box(self, x, y, w, h, fill="white", stroke=None, radius=12):
        self.d.rounded_rectangle((x, y, x + w, y + h), radius, fill, stroke, 2)

    def badge(self, x, y, w, label, color):
        self.box(x, y - 18, w, 36, color, radius=7)
        self.text(x + w // 2, y, label, 20, "white", "bold", "c", w - 6)

    def arrow(self, *points, color=WIRE, dashed=False):
        for (x, y), (u, v) in zip(points, points[1:]):
            length = abs(u - x) + abs(v - y)
            dx, dy = (u - x) // length, (v - y) // length
            for start in range(0, length, 16 if dashed else length):
                end = min(length, start + 10) if dashed else length
                self.d.line((x + start * dx, y + start * dy, x + end * dx, y + end * dy), color, 3)
        self.d.polygon([(u, v), (u - 13 * dx + 7 * dy, v - 13 * dy + 7 * dx),
                        (u - 13 * dx - 7 * dy, v - 13 * dy - 7 * dx)], color)

    def save(self, name):
        self.canvas.save(ASSETS / name, optimize=True)


def current_flow():
    g = Diagram(1, "设备借用与数据实体", "以 loan_request.id 串联流程。色块内的数字是申请状态码，不是步骤编号。", 1170)
    g.box(26, 166, 1268, 848, stroke=LINE, radius=18)
    g.box(42, 181, 1236, 54, "#EAF1F6", radius=8)
    for x, title in [(64, "申请状态"), (398, "分支与例外"), (688, "关联实体表")]:
        g.text(x, 208, title, 23, INK, "bold")
    g.text(1253, 208, "默认库：lending", 20, MUTED, align="r")
    g.d.line((660, 247, 660, 986), LINE, 2)
    rows = [
        ("10", "待审批", "申请人撤回", "80  已取消", "loan_request", "提交后生成申请单，记录申请人和设备类别。"),
        ("", "审批通过？", "否", "90  已驳回", "loan_request", "管理员录入审批结论，驳回后不再分配设备。"),
        ("", "有空闲设备？", "否", "91  缺货结束", "asset_category · asset_unit", "按 category_id 查可借设备，无库存则结束。"),
        ("20", "待领取", "", "", "loan_item · asset_unit", "通过 request_id 和 unit_id 关联申请与设备。"),
        ("30", "借用中", "", "", "loan_item · loan_request", "领取后写入实领时间，申请状态同步变为借用中。"),
        ("40", "已归还", "", "", "loan_item · asset_unit", "写入 returned_at，设备恢复可借。"),
    ]
    for i, (code, title, branch, outcome, table, detail) in enumerate(rows):
        y = 304 + i * 125
        color = BLUE if i == 0 else TEAL
        if code:
            g.box(64, y - 35, 282, 70, PALE[color], color)
            g.badge(83, y, 52, code, color)
            g.text(160, y, title, 26, color, "bold")
        else:
            diamond = [(205, y - 42), (354, y), (205, y + 42), (56, y)]
            g.d.polygon(diamond, PALE[GOLD])
            g.d.line(diamond + [diamond[0]], GOLD, 2)
            g.text(205, y, title, 22, GOLD, "bold", "c")
        if outcome:
            g.arrow((346 if code else 354, y), (452, y), color=GOLD, dashed=True)
            g.text(402, y - 20, branch, 18, GOLD, align="c")
            g.box(454, y - 28, 180, 56, PALE[GOLD])
            g.text(544, y, outcome, 21, GOLD, "bold", "c")
        if i < 5:
            g.arrow((205, y + (35 if code else 42)), (205, y + (82 if i < 2 else 89)))
            g.text(225, y + 63, ["审核", "是", "是，预留实物", "领取", "归还"][i], 19, MUTED)
            g.d.line((682, y + 62, 1268, y + 62), LINE, 2)
        g.text(688, y - 18, table, 24, BLUE if i < 3 else TEAL, "mono", limit=575)
        g.text(688, y + 22, detail, 22, MUTED, limit=575)
    for x, title, detail in [(30, "路径图例", "实线为主流程，虚线为提前结束。"),
                             (454, "状态边界", "预留不等于领取，以实领时间为准。"),
                             (878, "追溯入口", "按申请单号查借用明细和设备编号。")]:
        g.box(x, 1038, 412, 106, "#E5EEF4")
        g.text(x + 20, 1068, title, 23, INK, "bold")
        g.text(x + 20, 1111, detail, 21, MUTED, limit=375)
    g.save("current-flow.png")


def target_flow():
    g = Diagram(2, "设备借用：缺货时可选候补", "申请人可选择排队。设备归还后，系统优先为同类设备的候补申请预留实物。", 1420)
    cols = [30, 156, 564, 1290]
    cuts = [230, 386, 542, 724, 952, 1116, 1280]
    g.box(30, 170, 1260, 1110, "white", LINE)
    for i, title in enumerate(["阶段", "现状 · 人工分配", "本次目标 · 自动候补"]):
        x, end = cols[i:i+2]
        g.d.rectangle((x, 170, end, 230), TEAL if i == 2 else NAVY)
        g.text((x + end) // 2, 200, title, 24, "white", "bold", "c")
        if i:
            g.d.line((x, 230, x, 1280), LINE, 2)
    for i, stage in enumerate(["申请", "审批", "查库存", "分配", "领取", "归还"]):
        top, end = cuts[i:i+2]
        g.d.rectangle((32, top, 154, end - 2), "#E6EFF5")
        g.d.line((30, end, 1290, end), LINE, 2)
        y = (top + end) // 2
        g.badge(65, y - 20, 56, f"0{i+1}", NAVY)
        g.text(93, y + 28, stage, 22, INK, "bold", "c")

    def step(x, y, w, title, note, color=BLUE, tag=""):
        g.box(x, y - 51, w, 102, PALE[color], color)
        if tag:
            g.badge(x + 17, y - 19, 60, tag, color)
        g.text(x + w // 2 + (31 if tag else 0), y - 19, title, 24, color, "bold", "c", w - (100 if tag else 20))
        g.text(x + w // 2, y + 21, note, 21, MUTED, "regular", "c", w - 12)

    ys = [308, 464, 633, 819, 1034, 1198]
    current = [("提交借用申请", "选择设备类别"), ("管理员审批", "撤回或驳回则结束"),
               ("管理员查库存", "缺货时申请结束"), ("人工预留一台设备", "登记设备编号，等待领取"),
               ("核验后领取", "登记实领时间"), ("办理归还", "设备恢复可借")]
    for y, (title, note) in zip(ys, current):
        step(180, y, 360, title, note)
    for start, end in zip(ys, ys[1:]):
        g.arrow((360, start + 52), (360, end - 53))
    g.text(378, 701, "有库存", 19, MUTED)
    step(602, 308, 636, "申请时可勾选缺货候补", "未勾选时，缺货处理方式不变", GOLD, "调整")
    step(602, 464, 636, "管理员审批", "通过后检查库存；撤回或驳回则结束", BLUE, "原有")
    g.arrow((920, 360), (920, 411))
    g.arrow((920, 516), (920, 579))
    step(602, 633, 636, "系统检查同类设备库存", "无库存且未勾选候补：申请结束", GOLD, "调整")
    for x, label in [(753, "有库存"), (1087, "缺货且已勾选")]:
        g.arrow((920, 685), (920, 709), (x, 709), (x, 766))
        g.text(x + 13, 740, label, 19, MUTED)
    step(602, 819, 302, "预留设备", "关联实物，等待领取", BLUE, "原有")
    step(936, 819, 302, "候补队列", "按入队时间、单号排序", TEAL, "新增")
    g.arrow((1087, 871), (1087, 919), (859, 919), (859, 872), color=TEAL)
    g.text(974, 894, "补位并通知领取", 19, TEAL, "bold", "c")
    g.arrow((753, 871), (753, 981))
    step(602, 1034, 636, "核验后领取", "登记实领时间，借用开始", BLUE, "原有")
    g.arrow((920, 1086), (920, 1145))
    step(602, 1198, 636, "归还时检查候补队列", "优先为队首预留；无人候补则恢复可借", GOLD, "调整")
    g.arrow((1239, 1198), (1265, 1198), (1265, 819), (1240, 819), color=TEAL, dashed=True)
    g.text(1251, 1100, "唤醒候补", 18, TEAL, "bold", "r")
    for x, color, tag, note in [(40, BLUE, "原有", "沿用"), (226, TEAL, "新增", "新能力"), (430, GOLD, "调整", "规则变化")]:
        g.badge(x, 1347, 68, tag, color)
        g.text(x + 84, 1347, note, 21, MUTED)
    g.text(1278, 1347, "实线为办理流程，虚线为归还触发的另一笔申请。", 21, MUTED, align="r")
    g.save("target-flow.png")


def entity_relations():
    g = Diagram(3, "设备借用与候补 · 实体关系图", "一张申请单借用一台设备。候补记录只代表排队资格，实际分配以借用明细为准。", 1436)
    for x, tag, color in [(35, "原表 · 复用", BLUE), (206, "原表 · 加列", GOLD), (377, "新表", TEAL)]:
        g.badge(x, 194, 146, tag, color)
    for x, dashed, note in [(718, False, "字段关联"), (1010, True, "业务映射")]:
        g.arrow((x, 194), (x + 80, 194), dashed=dashed)
        g.text(x + 94, 194, note, 22, MUTED)

    def card(x, y, key, title, table, fields, note, color):
        tag = {BLUE: "原表 · 复用", GOLD: "原表 · 加列", TEAL: "新表"}[color]
        g.box(x, y, 500, 220, "white", color, 14)
        g.box(x + 2, y + 2, 496, 60, PALE[color], radius=12)
        g.badge(x + 16, y + 31, 57, key, color)
        g.text(x + 88, y + 31, title, 25, color, "bold")
        g.text(x + 478, y + 31, tag, 20, color, "bold", "r")
        g.text(x + 24, y + 94, table, 28, INK, "mono")
        g.text(x + 24, y + 138, fields, 20, MUTED, "mono", limit=457)
        g.d.line((x + 24, y + 162, x + 476, y + 162), LINE, 2)
        g.text(x + 24, y + 190, note, 21, INK, limit=457)

    for y, key, title, relation, ratio in [(300, "A", "设备目录", "category_id", "1 : N"),
                                           (665, "B", "申请与借用", "request_id", "1 : 0..1"),
                                           (1030, "C", "候补与通知", "entry_id", "1 : N")]:
        g.badge(39, y - 42, 44, key, NAVY)
        g.text(101, y - 42, title, 26, INK, "bold")
        g.arrow((541, y + 106), (777, y + 106))
        g.text(660, y + 78, relation, 21, INK, "mono", "c")
        g.text(660, y + 135, ratio, 22, MUTED, "mono", "c")
    card(39, 300, "A1", "设备类别", "asset_category", "id, name", "申请按类别提交，不指定设备编号。", BLUE)
    card(781, 300, "A2", "实物设备", "asset_unit", "id, category_id, state", "记录每台设备的可借、预留或借出状态。", BLUE)
    card(39, 665, "B1", "借用申请", "loan_request", "id, category_id, status, allow_wait", "新增 allow_wait，记录是否接受候补。", GOLD)
    card(781, 665, "B2", "借用明细", "loan_item", "request_id, unit_id, returned_at", "预留时创建，记录实际领取和归还时间。", BLUE)
    card(39, 1030, "C1", "候补记录", "wait_entry", "id, request_id, queued_at, state", "同类别按入队时间、申请单号依次补位。", TEAL)
    card(781, 1030, "C2", "通知任务", "notice_job", "id, entry_id, channel, status", "每个通知渠道单独投递，重试不重复分配。", TEAL)
    for x, y, label in [(298, 520, "category_id   1 : N"), (1026, 520, "unit_id   1 : N"),
                        (298, 885, "request_id   1 : 0..1")]:
        g.arrow((x, y + 1), (x, y + 143))
        g.text(x + 18, y + 45, label, 20, INK, "mono")
    g.arrow((1031, 886), (1031, 979), (475, 979), (475, 1028), color=TEAL, dashed=True)
    g.text(774, 946, "归还后唤醒同类别的候补队列", 21, TEAL, "bold", "c")
    g.box(39, 1289, 1242, 112, "#E5EEF4")
    g.text(64, 1323, "读图示例", 22, INK, "bold")
    g.text(64, 1366, "B1 缺货且接受候补时写入 C1，补位后生成 B2 和通知 C2。图中连线不代表数据库物理外键。", 22, MUTED, limit=1185)
    g.save("entity-relations.png")


if __name__ == "__main__":
    current_flow()
    target_flow()
    entity_relations()
