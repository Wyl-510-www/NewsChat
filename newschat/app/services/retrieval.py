# 用简单规则演示序号和指代。E 后续接入检索与筛选继承。
import re

from app.core.contracts import ChatRequest, News, Selection, State


# 优先处理手动选文，其次按旧清单取 ID，最后从本次数据中读文章。
def resolve(req: ChatRequest, state: State, rows: list[News]) -> Selection:
    ids = req.selected_ids.copy()
    if not ids:
        if "它" in req.message or "这条" in req.message:
            if len(state.selected_ids) != 1:
                return Selection(clarification="请先选中一条新闻，再使用指代。")
            ids.extend(state.selected_ids)
        for token in re.findall(r"第\s*([一二三四五六七八九十]+|\d+)\s*[条篇]", req.message):
            if not state.display_ids:
                return Selection(clarification="请先列出新闻，再按序号追问。")
            number = int(token) if token.isdecimal() else {"一": 1, "二": 2, "三": 3}.get(token, 0)
            if not 1 <= number <= len(state.display_ids):
                return Selection(clarification="序号超出当前清单，请重新选择。")
            ids.append(state.display_ids[number - 1])
    if ids:
        by_id = {row.id: row for row in rows}
        if any(i not in by_id for i in ids):
            return Selection(clarification="材料已失效，请重新列出新闻。")
        return Selection(refs=[by_id[i] for i in dict.fromkeys(ids)])
    if any(word in req.message for word in ("列出", "新闻", "热点", "清单")):
        return Selection(refs=rows[:3], replace_list=True)
    return Selection()
