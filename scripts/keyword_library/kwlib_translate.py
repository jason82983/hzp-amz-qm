# -*- coding: utf-8 -*-
"""词根直译兜底：来源文件没有中文释义时，按词根逐词直译。

只用于辅助理解，**不作为文案依据**（ERP 自带的中文优先于本模块）。
长词组优先：先查整词，再查双词组合，最后逐词拼接。
"""
import re

# 整词优先（含常见短语）
PHRASE = {
    'wallet chain': '钱包链', 'wallet chains': '钱包链', 'chain wallet': '链钱包',
    'wallet with chain': '带链钱包', 'wallets with chain': '带链钱包',
    'chain wallets': '链钱包', 'chain for wallet': '钱包用链',
    'pants chain': '裤链', 'pant chain': '裤链', 'pants chains': '裤链',
    'chain for pants': '裤子用链', 'chains for pants': '裤子用链',
    'jean chain': '牛仔裤链', 'jeans chain': '牛仔裤链', 'jean chains': '牛仔裤链',
    'chain for jeans': '牛仔裤用链', 'chains for jeans': '牛仔裤用链',
    'belt chain': '腰带链', 'chain belt': '链腰带', 'belt chains': '腰带链',
    'hip chain': '胯链', 'waist chain': '腰链', 'vest chain': '马甲链',
    'pocket chain': '裤袋链', 'pocket watch chain': '怀表链', 'watch chain': '表链',
    'key chain': '钥匙扣', 'keychain': '钥匙扣', 'key ring': '钥匙环',
    'purse chain': '女包链', 'purse chains': '女包链', 'bag chain': '包链',
    'bag charm': '包挂件', 'bag charms': '包挂件', 'handbag chain': '手袋链',
    'chain strap': '链条肩带', 'bag strap': '包带',
    'goth pants': '哥特裤', 'chain pants': '裤链',
    'mens wallet': '男士钱包', 'men wallet': '男士钱包', 'wallet for men': '男士钱包',
}

# 单词根
WORD = {
    # 主体
    'chain': '链', 'chains': '链', 'chained': '链', 'wallet': '钱包', 'wallets': '钱包',
    'purse': '女包', 'purses': '女包', 'bag': '包', 'bags': '包', 'handbag': '手袋',
    'pants': '裤', 'pant': '裤', 'jeans': '牛仔裤', 'jean': '牛仔裤', 'trousers': '裤',
    'belt': '腰带', 'belts': '腰带', 'buckle': '带扣', 'strap': '带',
    'pocket': '口袋', 'watch': '表', 'keychain': '钥匙扣', 'key': '钥匙', 'ring': '环',
    'charm': '挂件', 'charms': '挂件', 'pendant': '吊坠', 'necklace': '项链',
    'bracelet': '手镯', 'earring': '耳环', 'jewelry': '首饰', 'jewellery': '首饰',
    'accessories': '配饰', 'accessory': '配饰',
    # 风格
    'skull': '骷髅', 'skeleton': '骷髅', 'bone': '骨', 'goth': '哥特', 'gothic': '哥特',
    'punk': '朋克', 'steampunk': '蒸汽朋克', 'biker': '机车', 'motorcycle': '摩托',
    'rock': '摇滚', 'rocker': '摇滚', 'metal': '金属', 'emo': '情绪摇滚',
    'grunge': '垃圾摇滚', 'y2k': 'Y2K', 'retro': '复古', 'vintage': '复古',
    'victorian': '维多利亚', 'cyber': '赛博', 'cyberpunk': '赛博朋克',
    'halloween': '万圣节', 'christmas': '圣诞', 'valentine': '情人节',
    # 人群 / 性别
    'men': '男士', 'mens': '男士', 'man': '男士', 'male': '男士', 'women': '女士',
    'womens': '女士', 'woman': '女士', 'female': '女士', 'unisex': '中性',
    'kids': '儿童', 'kid': '儿童', 'boys': '男孩', 'girls': '女孩', 'baby': '婴儿',
    'boyfriend': '男友', 'girlfriend': '女友', 'husband': '丈夫', 'wife': '妻子',
    'dad': '爸爸', 'mom': '妈妈', 'father': '父亲', 'mother': '母亲',
    # 材质 / 颜色
    'silver': '银', 'gold': '金', 'golden': '金色', 'black': '黑', 'white': '白',
    'red': '红', 'blue': '蓝', 'green': '绿', 'pink': '粉', 'purple': '紫',
    'bronze': '青铜', 'copper': '铜', 'steel': '钢', 'stainless': '不锈钢',
    'leather': '皮', 'suede': '麂皮', 'denim': '牛仔', 'canvas': '帆布',
    'crystal': '水晶', 'rhinestone': '水钻', 'pearl': '珍珠', 'beads': '珠',
    'diamond': '钻', 'gunmetal': '枪色', 'antique': '古做旧', 'matte': '哑光',
    # 规格
    'long': '长', 'short': '短', 'thick': '粗', 'thin': '细', 'heavy': '重',
    'large': '大', 'small': '小', 'big': '大', 'wide': '宽', 'narrow': '窄',
    'double': '双层', 'single': '单层', 'detachable': '可拆卸', 'adjustable': '可调节',
    'elastic': '弹力', 'stretch': '弹力', 'zipper': '拉链', 'clip': '夹', 'clasp': '扣',
    'hook': '钩', 'lobster': '龙虾扣', 'swivel': '旋转扣', 'keyring': '钥匙环',
    # 场景 / 通用
    'costume': '装扮', 'cosplay': '角色扮演', 'party': '派对', 'gift': '礼物',
    'gifts': '礼物', 'set': '套装', 'sets': '套装', 'kit': '套装', 'pack': '装',
    'accessory': '配件', 'style': '风', 'design': '设计', 'custom': '定制',
    'personalized': '定制', 'handmade': '手工', 'unique': '独特', 'cool': '酷',
    'fashion': '时尚', 'trendy': '潮流', 'casual': '休闲', 'formal': '正式',
    'work': '工作', 'office': '办公', 'travel': '旅行', 'outdoor': '户外',
    'everyday': '日常', 'daily': '日常', 'wedding': '婚礼', 'birthday': '生日',
    'anniversary': '纪念日', 'christmas ': '圣诞',
    # 介词 / 虚词（直译时省略）
    'for': '', 'with': '', 'and': '', 'the': '', 'a': '', 'an': '', 'of': '',
    'to': '', 'in': '', 'on': '', 'or': '', 'my': '', 'your': '', 'no': '',
}

STOP = {'for', 'with', 'and', 'the', 'a', 'an', 'of', 'to', 'in', 'on', 'or'}


def translate(kw):
    """把关键词直译为中文；译不出返回 ''。"""
    k = (kw or '').strip().lower()
    if not k:
        return ''
    if k in PHRASE:
        return PHRASE[k]
    words = [w for w in re.split(r"[^a-z0-9']+", k) if w]
    if not words:
        return ''
    # 分段拼接（2026-11-03 PRD-14 首建修）：原实现「双词组合先命中就返回」，
    # 会把 `turtle solar lights outdoor garden` 译成「太阳能灯」——主语乌龟被丢掉，
    # 属于「拼出误导性中文」，与 PRD-08 立的「宁可空着」原则相悖。
    # 现改为「短语优先 + 逐词」的贪心分段：从左到右，先试双词短语，再试单词，
    # 只要有一段不认识就整句返回 ''（宁空不错）；能切全程才拼接。
    # PRD-14 实测：覆盖率不变（73.2%），P1 覆盖 88.2%→93.4%，
    # 且 `sea turtle gifts for women` = 「海龟礼物女士」而不是只剩「海龟」。
    parts = []
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        if w in STOP:
            i += 1
            continue
        if i + 1 < n:
            pair = '%s %s' % (w, words[i + 1])
            if pair in PHRASE:
                v = PHRASE[pair]
                if v and v not in parts:
                    parts.append(v)
                i += 2
                continue
        if w in WORD:
            v = WORD[w]
            if v and v not in parts:
                parts.append(v)
            i += 1
            continue
        return ''
    return ''.join(parts)


# ---------------- 礼品/纪念/职业致敬类补充词表（2026-11-03 PRD-08 首建补）----------------
# 起因：PRD-08（退休纪念天使雕塑）全库中文释义覆盖仅 5.4%、P0 只有 47%，原因是上方词表全部围绕
# 裤链/腰带/鞋类，retirement / angel / figurine / teacher 这些高频词一个都不认识，
# translate() 又「有一个词不认识就整词返回 ''」。此块只补**通用礼品与场景词**，
# 不涉产品判断，命中即填、不命中仍留空（宁可空着，也不拼出误导性中文）。
PHRASE.update({
    'thank you': '感谢', 'thank you gift': '感谢礼物', 'gift card': '礼卡',
    'cake topper': '蛋糕装饰插牌', 'gift basket': '礼品篮', 'gift box': '礼盒',
    'gift bag': '礼品袋', 'wine glass': '酒杯', 'water bottle': '水杯',
    'picture frame': '相框', 'photo frame': '相框', 'desk sign': '桌牌',
    'willow tree': '柳树（对标风格品牌）', 'high end': '高端',
    'sunflower': '向日葵', 'shadow box': '立体相框',
    'retirement gift': '退休礼物', 'retirement gifts': '退休礼物',
    'happy retirement': '快乐退休', 'retirement party': '退休派对',
    'retirement party decorations': '退休派对装饰', 'funny retirement gifts': '趣味退休礼物',
})

WORD.update({
    # 主题
    'retirement': '退休', 'retire': '退休', 'retired': '已退休', 'retiring': '即将退休',
    'angel': '天使', 'angels': '天使', 'angelic': '天使',
    'figurine': '雕塑摆件', 'figurines': '雕塑摆件', 'statue': '雕像', 'statues': '雕像',
    'sculpture': '雕塑', 'keepsake': '纪念摆件', 'ornament': '摆件',
    'collectible': '收藏摆件', 'memorial': '纪念', 'remembrance': '纪念',
    'sympathy': '慰问', 'guardian': '守护',
    # 职业 / 人群
    'teacher': '教师', 'teachers': '教师', 'nurse': '护士', 'nurses': '护士',
    'doctor': '医生', 'doctors': '医生', 'physician': '医生', 'coworker': '同事',
    'colleague': '同事', 'boss': '上级', 'principal': '校长', 'pastor': '牧师',
    'military': '军人', 'police': '警察', 'veteran': '退伍军人',
    'mailcarrier': '邮递员', 'trucker': '卡车司机', 'lady': '女士',
    'mom': '妈妈', 'mother': '母亲', 'mommy': '妈妈', 'grandma': '奶奶',
    'grandmother': '祖母', 'sister': '姐妹', 'friend': '朋友', 'friends': '朋友',
    'daughter': '女儿', 'aunt': '阿姨', 'niece': '侄女', 'wife': '妻子',
    'her': '她', 'you': '',
    # 宗教 / 情感
    'christian': '基督教', 'religious': '宗教', 'faith': '信仰', 'jesus': '耶稣',
    'cross': '十字架', 'prayer': '祈祷', 'blessing': '祝福', 'blessed': '蒙福',
    'scripture': '经文', 'bible': '圣经', 'church': '教会', 'catholic': '天主教',
    'inspirational': '励志', 'sentimental': '感性', 'thoughtful': '贴心',
    'meaningful': '有意义', 'elegant': '优雅', 'classy': '高级', 'special': '特别',
    # 场景 / 品类
    'appreciation': '致敬', 'thank': '感谢', 'decor': '装饰', 'decoration': '装饰',
    'banner': '横幅', 'balloon': '气球', 'balloons': '气球', 'topper': '装饰插牌',
    'sash': '绶带', 'napkins': '餐巾', 'plates': '盘子', 'tablecloth': '桌布',
    'favors': '回礼', 'cupcake': '纸杯蛋糕', 'countdown': '倒计时',
    'card': '贺卡', 'cards': '贺卡', 'greeting': '问候', 'mug': '马克杯',
    'tumbler': '随行杯', 'cup': '杯子', 'bottle': '瓶', 'glass': '玻璃杯',
    'candle': '蜡烛', 'blanket': '毛毯', 'pillow': '抱枕', 'frame': '相框',
    'plaque': '牌匾', 'sign': '标牌', 'book': '书', 'journal': '笔记本',
    'planner': '计划本', 'notebook': '笔记本', 'calendar': '日历', 'sticker': '贴纸',
    'necklace': '项链', 'bracelet': '手链', 'earring': '耳环', 'ring': '戒指',
    'jewelry': '首饰', 'pendant': '吊坠', 'pin': '别针', 'magnet': '磁贴',
    'tote': '手提袋', 'bag': '包', 'box': '盒', 'basket': '篮', 'money': '现金',
    'flower': '花', 'flowers': '花', 'plant': '植物', 'vase': '花瓶',
    'shirt': '衬衫', 'tshirt': 'T恤', 'sweatshirt': '卫衣', 'hoodie': '连帽衫',
    'socks': '袜子', 'hat': '帽子', 'cap': '帽子', 'scarf': '围巾', 'gloves': '手套',
    'apron': '围裙', 'sweater': '毛衣',
    'graduation': '毕业', 'easter': '复活节', 'halloween': '万圣节',
    'thanksgiving': '感恩节', 'valentine': '情人节', 'holiday': '节日',
    'housewarming': '乔迁', 'promotion': '升职', 'farewell': '送别',
    'christmas': '圣诞', 'present': '礼物', 'presents': '礼物',
    'home': '家', 'house': '房子', 'apartment': '公寓', 'new': '新',
    'desk': '办公桌', 'wall': '墙', 'garden': '花园', 'porch': '门廊',
    'year': '年', 'old': '岁', 'teen': '青少年',
    'happy': '快乐', 'funny': '趣味', 'perfect': '完美', 'best': '最佳',
    'cheap': '便宜', 'bulk': '批量', 'mini': '迷你', 'decorations': '装饰',
    'decorative': '装饰', 'female': '女士', 'womens': '女士', 'woman': '女士',
    'women': '女士', 'girl': '女孩', 'boy': '男孩', 'him': '他',
})


# ---------------- 乌龟太阳能/庭院装饰/太阳能灯类补充词表（2026-11-03 PRD-14 首建补）----------------
# 起因：PRD-14（太阳能乌龟雕塑）全库中文释义覆盖仅 17.7%、P1 只有 21%，H10 Cerebro 无中文列，
# 上方词表围绕裤链/鞋类/退休雕塑，turtle / solar / garden decor / planter 等一个都不认识。
# 此块只补**庭院装饰与太阳能场景的通用词根**，不涉产品判定；命中即填、不命中仍留空
# （沿用 PRD-08 原则：宁可空着，也不拼出误导性中文）。实测覆盖：全库 17.7%→73.2%、P0 100%、P1 88.2%、P2 82.6%。
STOP.update(set(['a', 'an', 'and', 'or', 'of', 'in', 'on', 'at', 'to', 'with', 'without', 'by', 'for', 'from', 'up', 'under', 'over', 'who', 'that', 'their', 'has', 'have', 'is', 'are', 'be', 'can', 'me', 'out', 'two', 'one', 'most', 'ever', 'last', 'same', 'next', 'like', 'd', 's', 'n', 'de', 'la', 'el', 'las', 'os', 'cor', 'decir', 'para', 'con', '25', '50', '60', '20', '30', '40', '70', '80', '10', '5', '35', '65', '2024', '2025', '2026', '70s', '40s', '30s', '70th', 'years', 'dollars', 'dollar', 'day', 'days', 'ideas', 'idea', 'everything', 'things', 'stuff', 'items', 'goods', 'products', 'amazon', 'prime', 'deals', 'sale', 'delivery', 'clearance', 'return', 'tomorrow', 'delivery', 'overnight', 'minute', 'first', 'number', 'numbers']))
PHRASE.update({
    'solar light': '太阳能灯', 'solar lights': '太阳能灯', 'solar lights outdoor': '户外太阳能灯',
    'outdoor solar lights': '户外太阳能灯', 'solar powered': '太阳能供电', 'solar garden': '太阳能庭院',
    'garden decor': '花园装饰', 'garden statue': '庭院雕像', 'garden statues': '庭院雕像',
    'garden figurine': '庭院摆件', 'garden ornament': '庭院摆件', 'garden decor for outside': '户外花园装饰',
    'garden decor outside': '户外花园装饰', 'yard decor': '庭院装饰', 'patio decor': '露台装饰',
    'lawn decor': '草坪装饰', 'outdoor decor': '户外装饰', 'outside decor': '户外装饰',
    'mothers day': '母亲节', 'mother\'s day': '母亲节', 'mothers day gift': '母亲节礼物',
    'mothers day gifts': '母亲节礼物', 'gifts for mom': '送给妈妈的礼物', 'gifts for women': '女性礼物',
    'gifts for her': '送给她的礼物', 'gifts for grandma': '送给奶奶的礼物', 'birthday gifts': '生日礼物',
    'christmas gifts': '圣诞礼物', 'house warming': '乔迁', 'house warming gifts': '乔迁礼物',
    'housewarming gifts': '乔迁礼物', 'sea turtle': '海龟', 'sea turtles': '海龟', 'turtle statue': '乌龟雕像',
    'turtle statues': '乌龟雕像', 'turtle figurine': '乌龟摆件', 'turtle figurines': '乌龟摆件',
    'turtle decor': '乌龟装饰', 'turtle garden decor': '乌龟庭院装饰', 'turtle ornament': '乌龟装饰摆件',
    'solar turtle': '太阳能乌龟', 'turtle gifts': '乌龟礼物', 'turtle gift': '乌龟礼物',
    'turtle light': '乌龟灯', 'turtle lights': '乌龟灯', 'tortoise decor': '陆龟装饰',
    'tortoise statue': '陆龟雕像', 'succulent planter': '多肉花盆', 'succulent planters': '多肉花盆',
    'solar statue': '太阳能雕像', 'solar statues': '太阳能雕像', 'solar garden statue': '太阳能庭院雕像',
    'solar garden decor': '太阳能庭院装饰', 'solar outdoor decor': '太阳能户外装饰', 'garden gnome': '花园小矮人摆件',
    'garden gnomes': '花园小矮人摆件',
})
WORD.update({
    'solar': '太阳能', 'solor': '太阳能', 'solares': '太阳能',
    'powered': '供电', 'light': '灯', 'lights': '灯',
    'lighting': '照明', 'lighted': '带灯', 'led': 'LED',
    'glow': '发光', 'glowing': '发光', 'lantern': '灯笼',
    'lanterns': '灯笼', 'lamp': '灯', 'lamps': '灯',
    'luces': '灯', 'power': '电源', 'sun': '阳光',
    'garden': '花园', 'gardens': '花园', 'gardening': '园艺',
    'jardin': '花园', 'yard': '庭院', 'yards': '庭院',
    'patio': '露台', 'patios': '露台', 'lawn': '草坪',
    'backyard': '后院', 'outdoor': '户外', 'outdoors': '户外',
    'outside': '户外', 'outdoorsy': '户外', 'exteriores': '户外',
    'front': '前院', 'door': '门', 'deck': '露台',
    'balcony': '阳台', 'pathway': '小径', 'path': '小径',
    'step': '台阶', 'steps': '台阶', 'stepping': '踏步',
    'landscape': '景观', 'landscaping': '景观', 'pond': '池塘',
    'pool': '泳池', 'water': '水', 'indoor': '室内',
    'hanging': '悬挂', 'window': '窗', 'kitchen': '厨房',
    'bed': '床', 'household': '家居', 'display': '展示',
    'table': '桌', 'top': '顶部', 'turtle': '乌龟',
    'turtles': '乌龟', 'tortoise': '陆龟', 'tortoises': '陆龟',
    # 2026-11-03 PRD-14 修：不收 'sea'（海）—— 逐词拼接会得到「海乌龟」，
    # 去掉后 `sea turtle` 走短语兜底得「海龟」，与 PHRASE 里的口径一致。
    'tortuga': '乌龟', 'tortugas': '乌龟', 'shell': '龟壳',
    'animal': '动物', 'animals': '动物', 'bird': '鸟',
    'bee': '蜜蜂', 'lion': '狮子', 'dragon': '龙',
    'snowman': '雪人', 'witch': '女巫', 'cauldron': '坩埚',
    'gargoyle': '石像鬼', 'eagle': '鹰', 'mermaid': '美人鱼',
    'peacock': '孔雀', 'corgi': '柯基', 'gnome': '小矮人',
    'gnomes': '小矮人', 'bunny': '兔子', 'rabbit': '兔子',
    'frog': '青蛙', 'cat': '猫', 'cats': '猫',
    'skull': '骷髅', 'skulls': '骷髅', 'fairy': '精灵',
    'lighthouse': '灯塔', 'ornament': '装饰摆件', 'ornaments': '装饰摆件',
    'statue': '雕像', 'statues': '雕像', 'sculpture': '雕塑',
    'sculptures': '雕塑', 'figurine': '摆件', 'figurines': '摆件',
    'resin': '树脂', 'ceramic': '陶瓷', 'pottery': '陶',
    'stone': '石头', 'stones': '石头', 'concrete': '混凝土',
    'craft': '手工', 'miniature': '微缩', 'signs': '标牌',
    'stake': '插杆', 'stakes': '插杆', 'art': '艺术',
    'planter': '花盆', 'planters': '花盆', 'pot': '花盆',
    'pots': '花盆', 'potted': '盆栽', 'plant': '植物',
    'plants': '植物', 'succulent': '多肉', 'succulents': '多肉',
    'cactus': '仙人掌', 'sunflower': '向日葵', 'sunflowers': '向日葵',
    'flower': '花', 'flowers': '花', 'tree': '树',
    'artificial': '仿真', 'whimsical': '奇幻', 'whimsy': '奇趣',
    'cute': '可爱', 'fun': '有趣', 'funny': '趣味',
    'unique': '独特', 'unusual': '特别', 'weird': '怪趣',
    'awesome': '超赞', 'beautiful': '漂亮', 'pretty': '好看',
    'nice': '不错', 'cozy': '温馨', 'boho': '波西米亚',
    'zen': '禅意', 'nautical': '航海风', 'tiki': '提基',
    'spooky': '阴森', 'gag': '整蛊', 'novelty': '新奇',
    'popular': '流行', 'practical': '实用', 'useful': '实用',
    'welcome': '欢迎', 'waterproof': '防水', 'themed': '主题',
    'seasonal': '季节性', 'tall': '高', 'tiny': '小巧',
    'little': '小', 'love': '爱', 'friendship': '友情',
    'lover': '爱好者', 'lovers': '爱好者', 'beach': '海滩',
    'cemetery': '墓地', 'gift': '礼物', 'gifts': '礼物',
    'gofts': '礼物', 'gufts': '礼物', 'goft': '礼物',
    'gifta': '礼物', 'guft': '礼物', 'fifts': '礼物',
    'hifts': '礼物', 'present': '礼物', 'presents': '礼物',
    'regalo': '礼物', 'regalos': '礼物', 'mother': '母亲',
    'mothers': '母亲', 'mother\'s': '母亲', 'mothersday': '母亲节',
    'madre': '母亲', 'madres': '母亲', 'mom': '妈妈',
    'moms': '妈妈', 'mom\'s': '妈妈', 'mama': '妈妈',
    'mum': '妈妈', 'morhers': '妈妈', 'grandma': '奶奶',
    'grandmas': '奶奶', 'granma': '奶奶', 'grabdma': '奶奶',
    'grandmother': '奶奶', 'abuela': '奶奶', 'nana': '外婆',
    'grandparents': '祖父母', 'grandparent': '祖父母', 'grandkids': '孙辈',
    'grandpa': '爷爷', 'wife': '妻子', 'wives': '妻子',
    'sister': '姐妹', 'sisters': '姐妹', 'son': '儿子',
    'daughter': '女儿', 'daughters': '女儿', 'parents': '父母',
    'parent': '父母', 'couple': '情侣', 'couples': '情侣',
    'bride': '新娘', 'groom': '新郎', 'stepmom': '继母',
    'neighbor': '邻居', 'neighbors': '邻居', 'hostess': '女主人',
    'ladies': '女士', 'adult': '成人', 'adults': '成人',
    'elderly': '长者', 'senior': '长者', 'seniors': '长者',
    'family': '家庭', 'friends': '朋友', 'women': '女士',
    'womans': '女士', 'wonen': '女士', 'women\'s': '女士',
    'woman\'s': '女士', 'mujer': '女性', 'gardeners': '园丁',
    'gardener': '园丁', 'house': '房子', 'houses': '房子',
    'adornos': '装饰', 'decoracion': '装饰', 'decore': '装饰',
    'cumplea': '生日', 'dia': '日', 'bday': '生日',
    'christmas': '圣诞', 'chrismas': '圣诞', 'navidad': '圣诞',
    'xmas': '圣诞', 'valentines': '情人节', 'spring': '春',
    'summer': '夏', 'fall': '秋', 'baskets': '篮子',
    'basket': '篮子', 'boxes': '盒子', 'box': '盒子',
    'yoga': '瑜伽', 'warming': '乔迁',
})


if __name__ == '__main__':
    import sys
    for w in sys.argv[1:]:
        print(w, '->', translate(w))
