from pathlib import Path

root = Path(__file__).resolve().parent.parent
path = root / "templates/club/statistics.html"
value = path.read_text(encoding="utf-8")
value = value.replace('</div><div class="detail-columns">', '</div><div class="notice-box">期间提交调整 {{ adjustment_count }} 次 · 逾期累计 {{ overdue_hours|floatformat:1 }} 小时。计划与实际时长分别统计，进行中计至当前时间。</div><div class="detail-columns">')
path.write_text(value, encoding="utf-8")
path = root / "templates/club/categories.html"
value = path.read_text(encoding="utf-8")
value = value.replace('{% for tag in tags %}<span>{{ tag.name }}</span>', '{% for tag in tags %}<a href="?tag_edit={{ tag.pk }}">{{ tag.name }}</a>')
value = value.replace('<p class="help-text">在物品编辑页可以新增规格标签、关联标签和维护替代关系。</p>', '<p class="help-text">点击标签可以编辑名称；在物品编辑页关联规格与替代关系。</p><form method="post" class="business-form">{% csrf_token %}<input name="action" type="hidden" value="tag">{% include "club/_fields.html" with form=tag_form %}<button class="secondary-button">保存规格标签</button></form>')
path.write_text(value, encoding="utf-8")
path = root / "templates/club/bookings.html"
value = path.read_text(encoding="utf-8")
value = value.replace('<button class="primary-button">查询</button>', '<label>使用开始日期<input type="date" name="start" value="{{ request.GET.start }}"></label><label>使用结束日期<input type="date" name="end" value="{{ request.GET.end }}"></label><button class="primary-button">查询</button>')
path.write_text(value, encoding="utf-8")
path = root / "templates/accounts/login.html"
value = path.read_text(encoding="utf-8").replace('OPEN TO POSSIBILITY / 08:00—22:00', 'OPEN TO COMMUNITY / SHARE THE GOOD')
path.write_text(value, encoding="utf-8")
path = root / "templates/workspace/base.html"
value = path.read_text(encoding="utf-8").replace('<span class="nav-indicator"></span>', '{% if active_page == "dashboard" %}<span class="nav-indicator"></span>{% endif %}')
path.write_text(value, encoding="utf-8")
