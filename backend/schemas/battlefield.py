"""Small reusable terrain vocabulary, backed by the existing grid rules."""
from typing import Literal
from pydantic import Field, model_serializer, model_validator
from schemas.gameplay import DomainModel
from schemas.encounter_objective import ObjectiveCell


class BattlefieldCell(ObjectiveCell):
    terrain: Literal['wall', 'total_cover', 'half_cover', 'three_quarters_cover', 'difficult', 'hazard', 'drop']
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default='', max_length=300)
    damage_dice: str | None = Field(default=None, pattern=r'^[1-4]d(4|6|8|10|12)$')
    damage_type: Literal['fire', 'cold', 'acid', 'poison', 'piercing', 'slashing', 'bludgeoning'] | None = None

    fall_from_z_ft: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False,
        description='Explicit original platform height in feet; required only for drop terrain.')
    landing_z_ft: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False,
        description='Explicit landing height in feet, strictly below fall_from_z_ft.')

    @model_validator(mode='after')
    def damage_only_on_hazards(self):
        if self.terrain != 'hazard' and (self.damage_dice or self.damage_type):
            raise ValueError('only hazards can deal damage')
        if self.terrain == 'drop':
            if (self.fall_from_z_ft is None or self.landing_z_ft is None
                    or self.fall_from_z_ft <= self.landing_z_ft):
                raise ValueError('drop terrain requires an explicit lower landing height')
        elif self.fall_from_z_ft is not None or self.landing_z_ft is not None:
            raise ValueError('only drop terrain can declare fall heights')
        return self


PropKind = Literal['brazier', 'chandelier', 'oil_barrel', 'barricade', 'alarm_bell']
PropInteraction = Literal['trigger', 'attack', 'sabotage']
PropDirection = Literal['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw']
PropState = Literal['intact', 'triggered', 'spilled', 'destroyed', 'disabled']

PROP_DEFAULTS = {
    'brazier': ('燃烧火盆', 11, 8, 0),
    'chandelier': ('悬挂吊灯', 13, 5, 15),
    'oil_barrel': ('易燃油桶', 11, 10, 0),
    'barricade': ('脆弱木掩体', 12, 15, 0),
    'alarm_bell': ('铜警钟', 14, 12, 0),
}


class InteractiveProp(ObjectiveCell):
    id: str | None = Field(default=None, min_length=1, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')
    kind: PropKind
    label: str | None = Field(default=None, min_length=1, max_length=80)
    z_ft: float | None = Field(default=None, ge=0, le=120, strict=True, allow_inf_nan=False)
    ac: int | None = Field(default=None, ge=5, le=25, strict=True)
    hp_max: int | None = Field(default=None, ge=1, le=100, strict=True)
    check_dc: int = Field(default=12, ge=8, le=25, strict=True)

    @model_validator(mode='after')
    def apply_kind_defaults(self):
        label, ac, hp, height = PROP_DEFAULTS[self.kind]
        self.id = self.id or f'{self.kind}-{self.x}-{self.y}'
        if self.label is not None and not self.label.strip():
            raise ValueError('prop label cannot be blank')
        self.label = self.label or label
        self.ac = ac if self.ac is None else self.ac
        self.hp_max = hp if self.hp_max is None else self.hp_max
        self.z_ft = height if self.z_ft is None else self.z_ft
        return self


class InteractivePropView(ObjectiveCell):
    id: str
    kind: PropKind
    label: str
    z_ft: float
    ac: int
    hp_max: int
    hp_current: int
    check_dc: int
    state: PropState
    available_interactions: list[PropInteraction]


class AuthoredBattlefield(DomainModel):
    theme: Literal['dungeon', 'mine', 'forest', 'ruins'] = 'dungeon'
    cells: list[BattlefieldCell] = Field(default_factory=list, max_length=160)
    props: list[InteractiveProp] = Field(default_factory=list, max_length=16)

    @model_serializer(mode='wrap')
    def preserve_omitted_props(self, handler):
        result = handler(self)
        if 'props' not in self.model_fields_set:
            result.pop('props', None)
        return result

    @model_validator(mode='after')
    def unique_cells(self):
        if len({(c.x, c.y) for c in self.cells}) != len(self.cells):
            raise ValueError('battlefield cells must be unique')
        prop_positions = {(prop.x, prop.y) for prop in self.props}
        if len(prop_positions) != len(self.props) or len({prop.id for prop in self.props}) != len(self.props):
            raise ValueError('interactive prop coordinates and ids must be unique')
        if any((cell.x, cell.y) in prop_positions and cell.terrain in {'wall', 'drop', 'total_cover'}
               for cell in self.cells):
            raise ValueError('interactive props require a tile without a wall or drop')
        return self
